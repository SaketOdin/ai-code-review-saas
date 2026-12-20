"""Unified-diff parsing.

The reviewer only ever sees the diff, never the full repository, so the parsed diff is
the ground truth for grounding: a finding must point at a file in the diff and at a line
that exists on the new side of one of its hunks. ``ParsedDiff.locate`` is what the
agent's ``get_file_context`` tool and the finding validator both use.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
_GIT_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")


class DiffParseError(ValueError):
    pass


@dataclass
class DiffLine:
    kind: str  # "+", "-", " "
    text: str
    old_no: int | None
    new_no: int | None


@dataclass
class Hunk:
    old_start: int
    new_start: int
    section: str
    lines: list[DiffLine] = field(default_factory=list)


@dataclass
class FileDiff:
    path: str
    old_path: str | None = None
    is_new: bool = False
    is_deleted: bool = False
    is_binary: bool = False
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def added(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "+")

    @property
    def removed(self) -> int:
        return sum(1 for h in self.hunks for ln in h.lines if ln.kind == "-")

    def new_lines(self) -> dict[int, DiffLine]:
        return {ln.new_no: ln for h in self.hunks for ln in h.lines if ln.new_no is not None}

    def added_line_numbers(self) -> set[int]:
        return {ln.new_no for h in self.hunks for ln in h.lines if ln.kind == "+" and ln.new_no is not None}


@dataclass
class ParsedDiff:
    files: list[FileDiff]

    def file(self, path: str) -> FileDiff | None:
        for f in self.files:
            if f.path == path:
                return f
        return None

    @property
    def paths(self) -> list[str]:
        return [f.path for f in self.files]

    @property
    def added_lines(self) -> int:
        return sum(f.added for f in self.files)

    def locate(self, path: str, line: int) -> bool:
        f = self.file(path)
        return f is not None and line in f.new_lines()

    def context(self, path: str, start: int, end: int) -> str:
        """Return new-side lines [start, end] of ``path`` that are visible in the diff.

        Lines outside the diff are not available (the service never has the full file);
        gaps are shown as ``...``.
        """
        f = self.file(path)
        if f is None:
            raise KeyError(path)
        lines = f.new_lines()
        out: list[str] = []
        prev: int | None = None
        for no in range(max(1, start), end + 1):
            ln = lines.get(no)
            if ln is None:
                continue
            if prev is not None and no != prev + 1:
                out.append("    ...")
            out.append(f"{no:>5} {'+' if ln.kind == '+' else ' '} {ln.text}")
            prev = no
        return "\n".join(out)

    def render_numbered(self) -> str:
        """Render the whole diff with new-side line numbers, for the model prompt."""
        parts: list[str] = []
        for f in self.files:
            status = " (new file)" if f.is_new else " (deleted)" if f.is_deleted else ""
            parts.append(f"=== {f.path}{status} (+{f.added} -{f.removed})")
            if f.is_binary:
                parts.append("    [binary file not shown]")
            for h in f.hunks:
                parts.append(f"@@ {h.section}".rstrip())
                for ln in h.lines:
                    no = f"{ln.new_no:>5}" if ln.new_no is not None else "     "
                    parts.append(f"{no} {ln.kind} {ln.text}")
        return "\n".join(parts)


def _strip_prefix(p: str) -> str:
    p = p.strip().split("\t", 1)[0]
    return p[2:] if p.startswith(("a/", "b/")) else p


def parse_unified_diff(text: str) -> ParsedDiff:
    """Parse ``git diff`` / ``git format-patch`` / GitHub ``.diff`` output.

    Hunk bodies are consumed by the line counts in the ``@@`` header, so a removed line
    that happens to start with ``--`` is never mistaken for a file header.
    """
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    hunk: Hunk | None = None
    old_no = new_no = old_left = new_left = 0
    pending_old: str | None = None

    for raw in text.splitlines():
        if hunk is not None and (old_left > 0 or new_left > 0):
            if raw.startswith("\\"):  # "\ No newline at end of file"
                continue
            tag, body = (raw[:1], raw[1:]) if raw else (" ", "")
            if tag == "+":
                hunk.lines.append(DiffLine("+", body, None, new_no))
                new_no, new_left = new_no + 1, new_left - 1
                continue
            if tag == "-":
                hunk.lines.append(DiffLine("-", body, old_no, None))
                old_no, old_left = old_no + 1, old_left - 1
                continue
            if tag == " ":
                hunk.lines.append(DiffLine(" ", body, old_no, new_no))
                old_no, new_no = old_no + 1, new_no + 1
                old_left, new_left = old_left - 1, new_left - 1
                continue
            hunk = None  # malformed/truncated hunk: fall through and treat as header text

        if raw.startswith("diff --git "):
            m = _GIT_HEADER_RE.match(raw)
            cur = FileDiff(path=_strip_prefix(m.group(2)) if m else raw.rsplit(" ", 1)[-1],
                           old_path=m.group(1) if m else None)
            files.append(cur)
            hunk, pending_old = None, None
        elif raw.startswith("--- "):
            pending_old = raw[4:]
        elif raw.startswith("+++ ") and pending_old is not None:
            new_path, old_path = raw[4:].strip(), pending_old.strip()
            if cur is None or cur.hunks:  # plain `diff -u` output without git headers
                cur = FileDiff(path="")
                files.append(cur)
            if new_path == "/dev/null":
                cur.is_deleted = True
                cur.path = cur.path or _strip_prefix(old_path)
            else:
                cur.path = _strip_prefix(new_path)
            if old_path == "/dev/null":
                cur.is_new = True
            else:
                cur.old_path = _strip_prefix(old_path)
            pending_old, hunk = None, None
        elif cur is not None and raw.startswith("Binary files "):
            cur.is_binary = True
        elif cur is not None and raw.startswith("new file mode"):
            cur.is_new = True
        elif cur is not None and raw.startswith("deleted file mode"):
            cur.is_deleted = True
        elif cur is not None and (m := _HUNK_RE.match(raw)):
            old_no, new_no = int(m.group(1)), int(m.group(3))
            old_left = int(m.group(2)) if m.group(2) is not None else 1
            new_left = int(m.group(4)) if m.group(4) is not None else 1
            hunk = Hunk(old_start=old_no, new_start=new_no, section=raw[2:].strip())
            cur.hunks.append(hunk)

    files = [f for f in files if f.path]
    if not files:
        raise DiffParseError("no file changes found; expected a unified diff")
    return ParsedDiff(files=files)
