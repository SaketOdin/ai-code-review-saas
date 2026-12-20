"""Claude adapter tests against a scripted fake SDK client. The real API is never called."""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2  # the anthropic SDK 2.x transport

from app.adapters.llm_claude import FALLBACK_BETA, ClaudeReviewer
from app.adapters.vectors import HashingEmbedder, MemoryVectorIndex
from app.agent.tools import ReviewToolbox
from app.domain.diff import parse_unified_diff
from app.domain.models import (
    FindingDraft,
    FindingReported,
    ReviewFailed,
    ReviewFinished,
    Severity,
    TextDelta,
    ToolCalled,
)
from app.ports import FollowUpRequest, ReviewRequest
from tests.conftest import SAMPLE_DIFF


def text_block(t: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=t)


def tool_block(id_: str, name: str, input_: Any) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=input_)


def message(content: list[Any], stop: str, explanation: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        content=content, stop_reason=stop, model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=80),
        stop_details=SimpleNamespace(explanation=explanation) if explanation else None,
    )


class FakeStream:
    def __init__(self, final: Any = None, texts: tuple[str, ...] = (), error: Exception | None = None) -> None:
        self._final, self._texts, self._error = final, texts, error

    async def __aenter__(self) -> FakeStream:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def _events(self) -> Any:
        for t in self._texts:
            yield SimpleNamespace(type="text", text=t)
        yield SimpleNamespace(type="content_block_stop")
        if self._error is not None:
            raise self._error

    def __aiter__(self) -> Any:
        return self._events()

    async def get_final_message(self) -> Any:
        return self._final


class FakeClient:
    def __init__(self, script: list[FakeStream]) -> None:
        self.script = script
        self.calls: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs: Any) -> FakeStream:
        self.calls.append(copy.deepcopy(kwargs))
        return self.script.pop(0)

    async def close(self) -> None:
        return None


VALID_FINDING = {
    "file": "app/db.py", "line": 6, "end_line": 6, "severity": "critical", "category": "security",
    "title": "SQL injection", "explanation": "f-string SQL", "suggestion": "use parameters",
}


def _req_and_tools(rules: list[str] | None = None) -> tuple[ReviewRequest, ReviewToolbox]:
    diff = parse_unified_diff(SAMPLE_DIFF)
    req = ReviewRequest(review_id="r1", title="t", diff=diff, rules=rules or [])
    return req, ReviewToolbox(diff, rules or ["Use parameterized SQL"], "org1", "r1", MemoryVectorIndex(),
                              HashingEmbedder())


async def _collect(reviewer: ClaudeReviewer, req: ReviewRequest, tools: ReviewToolbox) -> list[Any]:
    return [ev async for ev in reviewer.review(req, tools)]


async def test_request_follows_api_conventions() -> None:
    client = FakeClient([FakeStream(message([text_block("No issues.")], "end_turn"), texts=("No issues.",))])
    events = await _collect(ClaudeReviewer(client), *_req_and_tools())
    kw = client.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    assert kw["thinking"] == {"type": "adaptive"}
    assert kw["output_config"] == {"effort": "medium"}
    assert kw["betas"] == [FALLBACK_BETA] == ["server-side-fallback-2026-07-01"]
    assert kw["fallbacks"] == "default"
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    for forbidden in ("temperature", "top_p", "top_k", "tool_choice", "budget_tokens"):
        assert forbidden not in kw
    assert "budget_tokens" not in str(kw["thinking"])
    assert all(t["strict"] is True and t["eager_input_streaming"] is True for t in kw["tools"])
    assert all(t["input_schema"]["additionalProperties"] is False for t in kw["tools"])
    assert kw["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert [m["role"] for m in kw["messages"]] == ["user"], "no assistant prefill"
    assert isinstance(events[0], TextDelta) and isinstance(events[-1], ReviewFinished)


async def test_effort_is_configurable_and_fallback_optional() -> None:
    client = FakeClient([FakeStream(message([], "end_turn"))])
    await _collect(ClaudeReviewer(client, effort="high", refusal_fallback=False), *_req_and_tools())
    assert client.calls[0]["output_config"] == {"effort": "high"}
    assert "betas" not in client.calls[0] and "fallbacks" not in client.calls[0]


async def test_tool_loop_validates_inputs_and_returns_all_results_in_one_message() -> None:
    turn1 = message([
        text_block("Looking."),
        tool_block("t1", "get_project_rules", {}),
        tool_block("t2", "report_finding", VALID_FINDING),
        tool_block("t3", "report_finding", {"file": "app/db.py", "line": 3}),  # truncated input
        tool_block("t4", "get_file_context", {"path": "app/db.py", "start_line": 5, "end_line": 6}),
        tool_block("t5", "report_finding", {**VALID_FINDING, "file": "not/in/diff.py"}),
    ], "tool_use")
    turn2 = message([text_block("Summary: one critical issue.")], "end_turn")
    client = FakeClient([FakeStream(turn1, texts=("Looking.",)), FakeStream(turn2, texts=("Summary.",))])
    events = await _collect(ClaudeReviewer(client), *_req_and_tools())

    findings = [e.finding for e in events if isinstance(e, FindingReported)]
    assert len(findings) == 1 and findings[0].severity == Severity.critical and findings[0].line == 6
    assert {e.name for e in events if isinstance(e, ToolCalled)} == {"get_project_rules", "get_file_context"}
    done = events[-1]
    assert isinstance(done, ReviewFinished) and done.stop_reason == "end_turn"
    assert (done.input_tokens, done.output_tokens, done.cache_read_input_tokens) == (200, 40, 160)

    second = client.calls[1]["messages"]
    assert [m["role"] for m in second] == ["user", "assistant", "user"]
    results = second[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2", "t3", "t4", "t5"]
    by_id = {r["tool_use_id"]: r for r in results}
    assert "Use parameterized SQL" in by_id["t1"]["content"]
    assert by_id["t2"]["content"] == "recorded" and not by_id["t2"].get("is_error")
    assert by_id["t3"]["is_error"] is True and "INVALID_JSON" in by_id["t3"]["content"]
    assert "6 +" in by_id["t4"]["content"] or "    6" in by_id["t4"]["content"]
    assert by_id["t5"]["is_error"] is True and "not part of this diff" in by_id["t5"]["content"]


async def test_refusal_stops_without_running_tools() -> None:
    final = message([tool_block("t1", "report_finding", VALID_FINDING)], "refusal", explanation="policy")
    client = FakeClient([FakeStream(final)])
    events = await _collect(ClaudeReviewer(client), *_req_and_tools())
    assert not any(isinstance(e, FindingReported) for e in events)
    assert isinstance(events[-1], ReviewFailed) and events[-1].reason == "refusal" and events[-1].message == "policy"
    assert len(client.calls) == 1


async def test_max_tokens_never_runs_a_possibly_truncated_tool_call() -> None:
    final = message([tool_block("t1", "report_finding", VALID_FINDING)], "max_tokens")
    client = FakeClient([FakeStream(final)])
    events = await _collect(ClaudeReviewer(client), *_req_and_tools())
    assert not any(isinstance(e, FindingReported) for e in events)
    assert isinstance(events[-1], ReviewFinished) and events[-1].truncated is True


async def test_unparseable_stream_json_is_retried_then_fails() -> None:
    ok = message([text_block("done")], "end_turn")
    client = FakeClient([FakeStream(error=ValueError("bad json")), FakeStream(ok)])
    events = await _collect(ClaudeReviewer(client), *_req_and_tools())
    assert isinstance(events[-1], ReviewFinished) and len(client.calls) == 2

    client = FakeClient([FakeStream(error=ValueError("bad json")) for _ in range(3)])
    events = await _collect(ClaudeReviewer(client), *_req_and_tools())
    assert isinstance(events[-1], ReviewFailed) and events[-1].reason == "invalid_tool_json"


async def test_api_errors_become_review_failures() -> None:
    err = anthropic.APIStatusError(
        "overloaded", response=httpx2.Response(529, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")),
        body=None,
    )
    client = FakeClient([FakeStream(error=err)])
    events = await _collect(ClaudeReviewer(client), *_req_and_tools())
    assert isinstance(events[-1], ReviewFailed) and events[-1].reason == "provider_error" and "529" in events[-1].message


async def test_turn_limit_is_enforced() -> None:
    loop_turn = message([tool_block("t", "get_project_rules", {})], "tool_use")
    client = FakeClient([FakeStream(loop_turn) for _ in range(3)])
    events = await _collect(ClaudeReviewer(client, max_turns=3), *_req_and_tools())
    assert isinstance(events[-1], ReviewFinished) and events[-1].stop_reason == "max_turns"


async def test_follow_up_streams_text_without_tools() -> None:
    client = FakeClient([FakeStream(message([text_block("Use params.")], "end_turn"), texts=("Use ", "params."))])
    reviewer = ClaudeReviewer(client)
    finding = FindingDraft(file="a.py", line=1, severity=Severity.high, category="security", title="t",
                           explanation="e", suggestion="s")
    req = FollowUpRequest(finding=finding, diff_context="1 + x", question="Why?",
                          history=[{"question": "q0", "answer": "a0"}])
    events = [e async for e in reviewer.follow_up(req)]
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "Use params."
    kw = client.calls[0]
    assert "tools" not in kw
    assert [m["role"] for m in kw["messages"]] == ["user", "assistant", "user"]
    assert kw["thinking"] == {"type": "adaptive"} and kw["fallbacks"] == "default"
