"""The offline eval harness: scoring logic and a regression gate on the fake reviewer."""

from __future__ import annotations

from app.adapters.llm_fake import FakeReviewer
from app.domain.models import FindingDraft, Severity
from evals.run import load_spec, run_eval, score_case


def _f(file: str, line: int, category: str = "security") -> FindingDraft:
    return FindingDraft(file=file, line=line, severity=Severity.high, category=category, title="t", explanation="e")


def test_score_case_matching_rules() -> None:
    case = {"id": "c", "bugs": [{"file": "a.py", "lines": [10, 12], "category": "security", "note": "n1"},
                                {"file": "a.py", "lines": [30, 30], "category": "correctness", "note": "n2"}]}
    r = score_case(case, [_f("a.py", 13), _f("a.py", 11), _f("b.py", 30), _f("a.py", 31, "correctness")], tolerance=1)
    # 13 matches bug 1 (within tolerance); 11 is a duplicate for an already-matched bug -> FP.
    assert (r.true_positives, r.reported, r.category_matches) == (2, 4, 2)
    assert len(r.false_positives) == 2 and r.missed == []
    clean = score_case({"id": "clean", "bugs": []}, [_f("x.py", 1)], tolerance=1)
    assert clean.true_positives == 0 and clean.false_positives == ["x.py:1 t"]


async def test_fake_reviewer_eval_regression_gate() -> None:
    report = await run_eval(FakeReviewer(), load_spec())
    assert len(report.cases) >= 10
    assert report.expected >= 10
    # Gate values are a regression floor for the rule-based fake, not a claim about a model.
    assert report.recall >= 0.8
    assert report.precision >= 0.9
    clean = next(c for c in report.cases if c.id == "11_clean_refactor")
    assert clean.reported == 0
