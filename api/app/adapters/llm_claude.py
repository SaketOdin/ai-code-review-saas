"""AI agent service adapter: Claude via the official ``anthropic`` SDK.

Request shape (checked against the installed SDK, ``anthropic`` 2.x):

* ``client.beta.messages.stream(...)`` with ``betas=["server-side-fallback-2026-07-01"]`` and
  ``fallbacks="default"``: if the model declines for policy reasons, the API re-runs the
  request on its default fallback model inside the same call. ``final.model`` then names
  the model that actually served, which is what we store.
* ``model="claude-opus-5-5"``, ``thinking={"type": "adaptive"}``,
  ``output_config={"effort": <configurable, default "medium">}``. No ``budget_tokens``,
  no temperature/top_p/top_k, no assistant prefill, no forced ``tool_choice`` (the default
  ``auto`` is used, and the prompt steers the model to the tools).
* Structured findings come back through the ``report_finding`` tool, which is ``strict``.
  Every client tool sets ``eager_input_streaming: true``; because the API then skips input
  validation, every input is validated against the same JSON schema before it runs.
* The system prompt and the tool list are frozen and carry ``cache_control`` breakpoints,
  so repeated reviews read them from the prompt cache.
* ``stop_reason`` is checked on every turn before any tool runs: ``refusal`` ends the
  review with a clear error; ``max_tokens`` never runs a possibly-truncated tool call.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import anthropic

from app.agent.prompts import (
    FOLLOW_UP_SYSTEM_PROMPT,
    REVIEW_SYSTEM_PROMPT,
    follow_up_user_message,
    review_user_message,
)
from app.agent.tools import (
    GET_FILE_CONTEXT,
    GET_PROJECT_RULES,
    REPORT_FINDING,
    SEARCH_SIMILAR,
    TOOL_DESCRIPTIONS,
    TOOL_SCHEMAS,
    ToolInputError,
    finding_from_input,
    validate_tool_input,
)
from app.domain.models import (
    FindingReported,
    ReviewEvent,
    ReviewFailed,
    ReviewFinished,
    TextDelta,
    ToolCalled,
)
from app.ports import FollowUpRequest, ReviewRequest, ReviewTools

FALLBACK_BETA = "server-side-fallback-2026-07-01"
TOOL_ORDER = (GET_PROJECT_RULES, GET_FILE_CONTEXT, SEARCH_SIMILAR, REPORT_FINDING)
MAX_JSON_RETRIES = 2


def build_tools() -> list[dict[str, Any]]:
    """Deterministic tool list (stable order and content keeps the cache prefix stable)."""
    tools: list[dict[str, Any]] = [
        {
            "name": name,
            "description": TOOL_DESCRIPTIONS[name],
            "input_schema": TOOL_SCHEMAS[name],
            "strict": True,
            "eager_input_streaming": True,
        }
        for name in TOOL_ORDER
    ]
    tools[-1]["cache_control"] = {"type": "ephemeral"}
    return tools


class _Usage:
    def __init__(self) -> None:
        self.input = self.output = self.cache_read = 0

    def add(self, usage: Any) -> None:
        self.input += getattr(usage, "input_tokens", 0) or 0
        self.output += getattr(usage, "output_tokens", 0) or 0
        self.cache_read += getattr(usage, "cache_read_input_tokens", 0) or 0


class ClaudeReviewer:
    name = "claude"

    def __init__(
        self,
        client: Any | None = None,
        *,
        model: str = "claude-opus-5-5",
        effort: str = "medium",
        max_tokens: int = 64000,
        max_turns: int = 8,
        refusal_fallback: bool = True,
    ) -> None:
        # Zero-arg client: credentials resolve from ANTHROPIC_API_KEY or an `ant auth login`
        # profile. Tests inject a fake client and never touch the network.
        self._client: Any = client if client is not None else anthropic.AsyncAnthropic()
        self._model = model
        self._effort = effort
        self._max_tokens = max_tokens
        self._max_turns = max_turns
        self._refusal_fallback = refusal_fallback
        self._tools = build_tools()

    def request_kwargs(self, system_prompt: str) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self._effort},
            "system": [{"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}],
        }
        if self._refusal_fallback:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        return kwargs

    async def review(self, req: ReviewRequest, tools: ReviewTools) -> AsyncIterator[ReviewEvent]:
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": review_user_message(req.title, req.diff)}
        ]
        usage = _Usage()
        json_retries = 0
        turns = 0
        model = self._model
        while turns < self._max_turns:
            try:
                async with self._client.beta.messages.stream(
                    **self.request_kwargs(REVIEW_SYSTEM_PROMPT), tools=self._tools, messages=messages
                ) as stream:
                    async for event in stream:
                        if event.type == "text":
                            yield TextDelta(event.text)
                    final = await stream.get_final_message()
            except ValueError:
                # Streamed tool JSON the SDK could not parse at all. No complete tool_use
                # block exists to answer, so re-issue the turn (bounded). API errors are
                # typed anthropic exceptions, not ValueError, and are handled below.
                json_retries += 1
                if json_retries > MAX_JSON_RETRIES:
                    yield ReviewFailed("invalid_tool_json", "the model produced unparseable tool input")
                    return
                continue
            except anthropic.APIStatusError as exc:
                yield ReviewFailed("provider_error", f"Claude API error (HTTP {exc.status_code})")
                return
            except anthropic.APIConnectionError:
                yield ReviewFailed("provider_error", "could not reach the Claude API")
                return

            json_retries = 0
            turns += 1
            usage.add(final.usage)
            model = final.model or model

            if final.stop_reason == "refusal":
                details = getattr(final, "stop_details", None)
                explanation = getattr(details, "explanation", None) or "the model declined to review this diff"
                yield ReviewFailed("refusal", explanation)
                return
            if final.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": final.content})
                continue

            tool_uses = [b for b in final.content if b.type == "tool_use"]
            if final.stop_reason == "max_tokens":
                # A tool input cut off by max_tokens can still parse as a valid partial
                # object; never run it. Keep what was already reported.
                yield self._finished("max_tokens", model, usage, truncated=True)
                return
            if not tool_uses:
                yield self._finished(final.stop_reason or "end_turn", model, usage)
                return

            messages.append({"role": "assistant", "content": final.content})
            results: list[dict[str, Any]] = []
            for block in tool_uses:
                result, events = await self._run_tool(block, req, tools)
                results.append(result)
                for ev in events:
                    yield ev
            # All tool results go back in a single user message.
            messages.append({"role": "user", "content": results})

        yield self._finished("max_turns", model, usage, truncated=True)

    async def _run_tool(
        self, block: Any, req: ReviewRequest, tools: ReviewTools
    ) -> tuple[dict[str, Any], list[ReviewEvent]]:
        def error(msg: str) -> dict[str, Any]:
            return {"type": "tool_result", "tool_use_id": block.id, "is_error": True, "content": msg}

        try:
            args = validate_tool_input(block.name, block.input)
        except ToolInputError as exc:
            payload = json.dumps({"INVALID_JSON": str(exc), "input": block.input}, default=str)
            return error(payload), []

        try:
            if block.name == REPORT_FINDING:
                finding = finding_from_input(args, req.diff)
                ok = {"type": "tool_result", "tool_use_id": block.id, "content": "recorded"}
                return ok, [FindingReported(finding)]
            if block.name == GET_FILE_CONTEXT:
                text = tools.get_file_context(args["path"], args["start_line"], args["end_line"])
                summary = f"{args['path']}:{args['start_line']}-{args['end_line']}"
                return {"type": "tool_result", "tool_use_id": block.id, "content": text}, [
                    ToolCalled(GET_FILE_CONTEXT, summary)
                ]
            if block.name == GET_PROJECT_RULES:
                rules = await tools.get_project_rules()
                text = "\n".join(f"- {r}" for r in rules) or "(this project has no custom rules)"
                return {"type": "tool_result", "tool_use_id": block.id, "content": text}, [
                    ToolCalled(GET_PROJECT_RULES, f"{len(rules)} rule(s)")
                ]
            if block.name == SEARCH_SIMILAR:
                hits = await tools.search_similar_findings(args["query"], 5)
                text = json.dumps([h.__dict__ for h in hits]) if hits else "[]"
                return {"type": "tool_result", "tool_use_id": block.id, "content": text}, [
                    ToolCalled(SEARCH_SIMILAR, f"{len(hits)} similar finding(s)")
                ]
        except ToolInputError as exc:
            return error(str(exc)), []
        return error(f"unknown tool {block.name!r}"), []

    async def follow_up(self, req: FollowUpRequest) -> AsyncIterator[ReviewEvent]:
        f = req.finding
        finding_text = (
            f"[{f.severity.value}] {f.title}\nFile: {f.file}:{f.line}\nCategory: {f.category}\n"
            f"Explanation: {f.explanation}\nSuggestion: {f.suggestion}"
        )
        messages: list[dict[str, Any]] = []
        for turn in req.history:
            messages.append({"role": "user", "content": turn["question"]})
            messages.append({"role": "assistant", "content": turn["answer"]})
        messages.append(
            {"role": "user", "content": follow_up_user_message(finding_text, req.diff_context, req.question)}
        )
        usage = _Usage()
        try:
            async with self._client.beta.messages.stream(
                **self.request_kwargs(FOLLOW_UP_SYSTEM_PROMPT), messages=messages
            ) as stream:
                async for event in stream:
                    if event.type == "text":
                        yield TextDelta(event.text)
                final = await stream.get_final_message()
        except anthropic.APIStatusError as exc:
            yield ReviewFailed("provider_error", f"Claude API error (HTTP {exc.status_code})")
            return
        except anthropic.APIConnectionError:
            yield ReviewFailed("provider_error", "could not reach the Claude API")
            return
        usage.add(final.usage)
        if final.stop_reason == "refusal":
            yield ReviewFailed("refusal", "the model declined to answer this question")
            return
        yield self._finished(final.stop_reason or "end_turn", final.model or self._model, usage,
                             truncated=final.stop_reason == "max_tokens")

    @staticmethod
    def _finished(stop: str, model: str, usage: _Usage, truncated: bool = False) -> ReviewFinished:
        return ReviewFinished(
            stop_reason=stop, model=model, input_tokens=usage.input, output_tokens=usage.output,
            cache_read_input_tokens=usage.cache_read, truncated=truncated,
        )

    async def close(self) -> None:
        await self._client.close()
