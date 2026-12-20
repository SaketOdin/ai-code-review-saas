"""Diff parsing, agent tool validation and the fake reviewer's rule set."""

from __future__ import annotations

import pytest

from app.agent.tools import TOOL_SCHEMAS, ToolInputError, finding_from_input, validate_tool_input
from app.domain.diff import DiffParseError, parse_unified_diff
from tests.conftest import SAMPLE_DIFF

MULTI = """\
diff --git a/src/a.py b/src/a.py
index 1..2 100644
--- a/src/a.py
+++ b/src/a.py
@@ -10,4 +10,4 @@ def handler():
     x = 1
--- this removed line starts with dashes
+++ this added line starts with pluses
     y = 2
     return x
diff --git a/new.txt b/new.txt
new file mode 100644
--- /dev/null
+++ b/new.txt
@@ -0,0 +1,2 @@
+hello
+world
diff --git a/old.txt b/old.txt
deleted file mode 100644
--- a/old.txt
+++ /dev/null
@@ -1 +0,0 @@
-bye
diff --git a/img.png b/img.png
Binary files a/img.png and b/img.png differ
"""


def test_parses_multi_file_diff_with_tricky_lines() -> None:
    d = parse_unified_diff(MULTI)
    assert d.paths == ["src/a.py", "new.txt", "old.txt", "img.png"]
    a = d.file("src/a.py")
    assert a is not None and a.added == 1 and a.removed == 1
    assert a.new_lines()[11].text == "++ this added line starts with pluses"
    assert d.locate("src/a.py", 13) and not d.locate("src/a.py", 14)
    new = d.file("new.txt")
    assert new is not None and new.is_new and new.added_line_numbers() == {1, 2}
    old = d.file("old.txt")
    assert old is not None and old.is_deleted and old.removed == 1
    img = d.file("img.png")
    assert img is not None and img.is_binary


def test_context_and_render() -> None:
    d = parse_unified_diff(SAMPLE_DIFF)
    ctx = d.context("app/db.py", 5, 6)
    assert "    5 + def get_user" in ctx and "    6 +" in ctx
    rendered = d.render_numbered()
    assert "=== app/db.py (+7 -2)" in rendered
    with pytest.raises(KeyError):
        d.context("missing.py", 1, 2)


def test_plain_diff_without_git_headers() -> None:
    d = parse_unified_diff("--- a.txt\t2024-01-01\n+++ b.txt\t2024-01-02\n@@ -1 +1 @@\n-a\n+b\n")
    assert d.paths == ["b.txt"]


def test_rejects_non_diff_input() -> None:
    with pytest.raises(DiffParseError):
        parse_unified_diff("just some text\nnot a diff")


def test_tool_input_validation() -> None:
    ok = {"file": "app/db.py", "line": 6, "end_line": 6, "severity": "high", "category": "security",
          "title": "t", "explanation": "e", "suggestion": "s"}
    assert validate_tool_input("report_finding", ok) == ok
    for bad in ({**ok, "severity": "urgent"}, {**ok, "extra": 1}, {k: v for k, v in ok.items() if k != "title"},
                {**ok, "line": "six"}, "not an object"):
        with pytest.raises(ToolInputError):
            validate_tool_input("report_finding", bad)
    with pytest.raises(ToolInputError):
        validate_tool_input("rm_rf", {})


def test_finding_grounding() -> None:
    d = parse_unified_diff(SAMPLE_DIFF)
    base = {"file": "app/db.py", "line": 6, "end_line": 8, "severity": "high", "category": "security",
            "title": " t ", "explanation": "e", "suggestion": "s"}
    f = finding_from_input(base, d)
    assert f.title == "t" and f.end_line == 8
    with pytest.raises(ToolInputError):
        finding_from_input({**base, "file": "other.py"}, d)
    with pytest.raises(ToolInputError):
        finding_from_input({**base, "line": 0}, d)


def test_strict_schemas_are_closed_and_fully_required() -> None:
    for schema in TOOL_SCHEMAS.values():
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
