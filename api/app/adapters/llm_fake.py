"""Deterministic fake reviewer for demo mode, tests and the offline eval.

It is NOT a language model: it pattern-matches added lines against a small rule set,
calls the same tools the real agent uses (project rules, file context), and streams a
narrative so the UI behaves exactly as it does with Claude. Its job is to exercise the
pipeline (streaming, tools, persistence, quotas, eval scoring) with zero keys and zero
cost; it says nothing about model quality.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

from app.domain.models import (
    FindingDraft,
    FindingReported,
    ReviewEvent,
    ReviewFinished,
    Severity,
    TextDelta,
    ToolCalled,
)
from app.ports import FollowUpRequest, ReviewRequest, ReviewTools


@dataclass(frozen=True)
class Rule:
    pattern: re.Pattern[str]
    severity: Severity
    category: str
    title: str
    explanation: str
    suggestion: str


def _r(pattern: str, sev: Severity, cat: str, title: str, why: str, fix: str) -> Rule:
    return Rule(re.compile(pattern), sev, cat, title, why, fix)


RULES: tuple[Rule, ...] = (
    _r(r"""(execute|executemany|raw|query)\s*\(\s*(f["']|["'][^"']*["']\s*(%|\+|\.format\())""",
       Severity.critical, "security", "SQL built from string interpolation",
       "User-controlled values are interpolated into SQL text, which allows SQL injection.",
       "Use parameterized queries, e.g. cursor.execute('... WHERE id = %s', (user_id,))."),
    _r(r"""(?i)\b(?:[a-z0-9]+_)*(api_?key|secret|password|passwd|token)\b\s*[:=]\s*["'][A-Za-z0-9_\-/+]{8,}["']""",
       Severity.high, "security", "Hard-coded credential",
       "A secret is committed in source code; anyone with repository access can use it.",
       "Load it from the environment or a secret manager and rotate the exposed value."),
    _r(r"\b(eval|exec)\s*\(", Severity.high, "security", "Dynamic code execution",
       "eval/exec on data that may be user-influenced allows arbitrary code execution.",
       "Parse the input explicitly (e.g. json.loads or ast.literal_eval) instead of executing it."),
    _r(r"shell\s*=\s*True", Severity.high, "security", "Shell command built with shell=True",
       "Passing a command string to the shell allows command injection if any part is user input.",
       "Pass an argument list with shell=False, e.g. subprocess.run(['git', 'log', ref])."),
    _r(r"verify\s*=\s*False", Severity.high, "security", "TLS certificate verification disabled",
       "Disabling certificate verification allows man-in-the-middle attacks.",
       "Remove verify=False; configure a CA bundle if a private CA is needed."),
    _r(r"\byaml\.load\((?![^)]*Loader)", Severity.high, "security", "Unsafe YAML load",
       "yaml.load without a safe Loader can construct arbitrary Python objects.",
       "Use yaml.safe_load(...)."),
    _r(r"\bpickle\.loads?\(", Severity.high, "security", "Unpickling untrusted data",
       "pickle can execute arbitrary code while loading data from an untrusted source.",
       "Use a data-only format such as JSON for untrusted input."),
    _r(r"\.innerHTML\s*=", Severity.high, "security", "Possible XSS via innerHTML",
       "Assigning unsanitized strings to innerHTML allows cross-site scripting.",
       "Use textContent, or sanitize the HTML with a vetted library."),
    _r(r"range\(\s*len\([^)]*\)\s*\+\s*1\s*\)|<=\s*len\(", Severity.high, "correctness",
       "Off-by-one: loop runs past the end",
       "The bound includes len(...), so the last iteration indexes one element past the end.",
       "Use range(len(items)) or iterate over the items directly."),
    _r(r"^\s*except\s*:\s*$|except\s+Exception\s*:\s*pass", Severity.medium, "error-handling",
       "Exception swallowed",
       "A broad except hides real failures (including KeyboardInterrupt for a bare except).",
       "Catch the specific exception you expect and log or re-raise the rest."),
    _r(r"def\s+\w+\([^)]*=\s*(\[\]|\{\}|set\(\))", Severity.medium, "correctness",
       "Mutable default argument",
       "The default list/dict is created once and shared between calls, so state leaks across calls.",
       "Default to None and create the container inside the function."),
    _r(r"requests\.(get|post|put|delete|patch)\((?![^)]*timeout)", Severity.medium, "error-handling",
       "HTTP call without a timeout",
       "Without a timeout the request can hang forever and exhaust workers.",
       "Pass an explicit timeout, e.g. requests.get(url, timeout=10)."),
    _r(r"hashlib\.(md5|sha1)\(", Severity.medium, "security", "Weak hash function",
       "MD5/SHA-1 are not suitable for passwords or integrity checks against an attacker.",
       "Use a password hash (argon2/bcrypt) for passwords, or SHA-256 for integrity."),
    _r(r"[!=]=\s*None\b", Severity.low, "maintainability", "Comparison to None with ==",
       "== None can be overridden by __eq__; identity comparison is the reliable check.",
       "Use 'is None' / 'is not None'."),
)


async def _stream_words(text: str, delay_s: float) -> AsyncIterator[TextDelta]:
    for i, word in enumerate(text.split(" ")):
        yield TextDelta(word if i == 0 else " " + word)
        if delay_s:
            await asyncio.sleep(delay_s)


def _rule_tokens(rules: list[str]) -> list[tuple[str, str]]:
    """Project rules like "Do not use `print(` in library code" become literal matchers."""
    out: list[tuple[str, str]] = []
    for rule in rules:
        for token in re.findall(r"`([^`]+)`", rule):
            out.append((token, rule))
    return out


class FakeReviewer:
    name = "fake"

    def __init__(self, delay_ms: int = 0) -> None:
        self._delay = delay_ms / 1000

    async def review(self, req: ReviewRequest, tools: ReviewTools) -> AsyncIterator[ReviewEvent]:
        diff = req.diff
        async for d in _stream_words(
            f"Reviewing {len(diff.files)} file(s) with {diff.added_lines} added line(s).", self._delay
        ):
            yield d
        rules = await tools.get_project_rules()
        yield ToolCalled("get_project_rules", f"{len(rules)} rule(s)")
        rule_tokens = _rule_tokens(rules)

        findings: list[FindingDraft] = []
        for f in diff.files:
            if f.is_binary or f.is_deleted:
                continue
            lines = f.new_lines()
            for no in sorted(f.added_line_numbers()):
                text = lines[no].text
                for rule in RULES:
                    if rule.pattern.search(text):
                        findings.append(FindingDraft(
                            file=f.path, line=no, severity=rule.severity, category=rule.category,
                            title=rule.title, explanation=rule.explanation, suggestion=rule.suggestion,
                        ))
                        break
                for token, rule_text in rule_tokens:
                    if token in text:
                        findings.append(FindingDraft(
                            file=f.path, line=no, severity=Severity.low, category="maintainability",
                            title=f"Project rule: {rule_text[:80]}",
                            explanation=f"This line violates the project rule: {rule_text}",
                            suggestion="Follow the project convention or document the exception.",
                        ))

        for finding in sorted(findings, key=FindingDraft.sort_key):
            ctx = tools.get_file_context(finding.file, max(1, finding.line - 2), finding.line + 2)
            yield ToolCalled("get_file_context", f"{finding.file}:{finding.line} ({len(ctx.splitlines())} lines)")
            yield FindingReported(finding)
            if self._delay:
                await asyncio.sleep(self._delay * 3)

        if findings:
            worst = min(findings, key=FindingDraft.sort_key).severity.value
            summary = (f"\n\nSummary: found {len(findings)} issue(s); the most severe is {worst}. "
                       "Address critical and high findings before merging.")
        else:
            summary = "\n\nSummary: no issues found by the demo reviewer's rule set."
        async for d in _stream_words(summary, self._delay):
            yield d
        yield ReviewFinished(stop_reason="end_turn", model="fake-reviewer")

    async def follow_up(self, req: FollowUpRequest) -> AsyncIterator[ReviewEvent]:
        f = req.finding
        text = (
            f"About '{f.title}' at {f.file}:{f.line}: {f.explanation} "
            f"Suggested fix: {f.suggestion} "
            f"(Demo mode: this answer is generated from the finding itself, not by a model. "
            f"You asked: \"{req.question.strip()[:200]}\")"
        )
        async for d in _stream_words(text, self._delay):
            yield d
        yield ReviewFinished(stop_reason="end_turn", model="fake-reviewer")

    async def close(self) -> None:
        return None
