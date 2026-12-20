"""Reviewer agent tools: JSON schemas (single source of truth), validation and execution.

The same schema dict is sent to Claude as a ``strict`` tool definition and used locally
to validate every tool input before it runs. With ``eager_input_streaming`` the API
does not validate inputs for us, and the SDK's tolerant JSON parser can hand back a
truncated object, so local validation is mandatory, not defensive decoration.
"""

from __future__ import annotations

from typing import Any

import jsonschema

from app.adapters.vectors import HashingEmbedder
from app.domain.diff import ParsedDiff
from app.domain.models import CATEGORIES, FindingDraft, Severity
from app.ports import SimilarFinding, VectorIndex

REPORT_FINDING = "report_finding"
GET_FILE_CONTEXT = "get_file_context"
GET_PROJECT_RULES = "get_project_rules"
SEARCH_SIMILAR = "search_similar_findings"

TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    GET_FILE_CONTEXT: {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path exactly as shown after '===' in the diff."},
            "start_line": {"type": "integer", "description": "First new-side line number (1-based)."},
            "end_line": {"type": "integer", "description": "Last new-side line number, inclusive."},
        },
        "required": ["path", "start_line", "end_line"],
        "additionalProperties": False,
    },
    GET_PROJECT_RULES: {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    },
    SEARCH_SIMILAR: {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Short description of the suspected issue."},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    REPORT_FINDING: {
        "type": "object",
        "properties": {
            "file": {"type": "string", "description": "File path exactly as shown in the diff."},
            "line": {"type": "integer", "description": "New-side line number where the issue is."},
            "end_line": {"type": "integer", "description": "Last line of the issue; equal to line if one line."},
            "severity": {"type": "string", "enum": [s.value for s in Severity]},
            "category": {"type": "string", "enum": list(CATEGORIES)},
            "title": {"type": "string", "description": "One-line summary, under 100 characters."},
            "explanation": {"type": "string", "description": "Why this is a problem and its impact."},
            "suggestion": {"type": "string", "description": "Concrete fix; code is welcome."},
        },
        "required": ["file", "line", "end_line", "severity", "category", "title", "explanation", "suggestion"],
        "additionalProperties": False,
    },
}

TOOL_DESCRIPTIONS = {
    GET_FILE_CONTEXT: (
        "Return numbered new-side lines of one file from the diff under review. Only lines present "
        "in the diff are available; use it to re-read a region precisely before reporting a finding."
    ),
    GET_PROJECT_RULES: (
        "Return the project's custom review rules (team conventions). Call this once near the start "
        "of every review; violations of these rules are findings."
    ),
    SEARCH_SIMILAR: (
        "Search this organization's past review findings for similar issues. Useful to keep "
        "severity consistent with earlier reviews. Returns titles, files and similarity scores."
    ),
    REPORT_FINDING: (
        "Record one code review finding. Call once per distinct issue, pointing at the exact new-side "
        "line from the diff. Do not report style nits unless a project rule requires it."
    ),
}


class ToolInputError(ValueError):
    pass


_validators = {name: jsonschema.Draft202012Validator(schema) for name, schema in TOOL_SCHEMAS.items()}


def validate_tool_input(name: str, args: object) -> dict[str, Any]:
    validator = _validators.get(name)
    if validator is None:
        raise ToolInputError(f"unknown tool {name!r}")
    if not isinstance(args, dict):
        raise ToolInputError("tool input must be a JSON object")
    errors = sorted(validator.iter_errors(args), key=lambda e: list(e.path))
    if errors:
        raise ToolInputError("; ".join(f"{'/'.join(map(str, e.path)) or '<root>'}: {e.message}" for e in errors))
    return args


def finding_from_input(args: dict[str, Any], diff: ParsedDiff) -> FindingDraft:
    """Build a finding from validated ``report_finding`` input.

    A finding on a file that is not in the diff is rejected (the model gets an error
    tool_result and can correct itself). A line that is not visible in the diff is kept;
    the review service flags it ``line_verified=False`` so the UI shows lower confidence.
    """
    if diff.file(args["file"]) is None:
        raise ToolInputError(f"file {args['file']!r} is not part of this diff; files: {', '.join(diff.paths)}")
    line = int(args["line"])
    if line < 1:
        raise ToolInputError("line must be >= 1")
    end_line = int(args["end_line"])
    finding = FindingDraft(
        file=args["file"],
        line=line,
        end_line=end_line if end_line > line else None,
        severity=Severity(args["severity"]),
        category=args["category"],
        title=args["title"].strip()[:300],
        explanation=args["explanation"].strip(),
        suggestion=args["suggestion"].strip(),
    )
    return finding


class ReviewToolbox:
    """Concrete ``ReviewTools`` bound to one review and one tenant."""

    def __init__(self, diff: ParsedDiff, rules: list[str], org_id: str, review_id: str,
                 index: VectorIndex, embedder: HashingEmbedder) -> None:
        self._diff = diff
        self._rules = rules
        self._org = org_id
        self._review = review_id
        self._index = index
        self._embedder = embedder

    def get_file_context(self, path: str, start_line: int, end_line: int) -> str:
        if end_line < start_line:
            raise ToolInputError("end_line must be >= start_line")
        if end_line - start_line > 400:
            end_line = start_line + 400
        try:
            out = self._diff.context(path, start_line, end_line)
        except KeyError:
            raise ToolInputError(f"file {path!r} is not part of this diff") from None
        return out or "(no lines from that range are visible in the diff)"

    async def get_project_rules(self) -> list[str]:
        return list(self._rules)

    async def search_similar_findings(self, query: str, limit: int = 5) -> list[SimilarFinding]:
        return await self._index.search(self._org, self._embedder.embed(query), limit,
                                        exclude_review=self._review)
