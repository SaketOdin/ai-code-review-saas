"""Offline eval of the reviewer: planted-bug recall and precision.

    python -m evals.run                      # fake reviewer (deterministic, no keys) - runs in CI
    python -m evals.run --live               # Claude (needs credentials; costs money; never in CI)
    python -m evals.run --min-recall 0.8 --min-precision 0.9 --out eval-report.json

Scoring: each case lists planted bugs as (file, new-side line range). A reported finding
matches a bug when the file is equal and its line is within the range +/- tolerance. Each
bug can be matched by at most one finding (greedy, in report order). Findings that match
no bug count as false positives; the clean case measures noise.

With the fake reviewer the numbers measure the pipeline and its regex rule set, not a
language model. Use ``--live`` to measure Claude.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.adapters.vectors import HashingEmbedder, MemoryVectorIndex
from app.agent.tools import ReviewToolbox
from app.domain.diff import parse_unified_diff
from app.domain.models import FindingDraft, FindingReported, ReviewFailed
from app.ports import ReviewerLLM, ReviewRequest

EVAL_DIR = Path(__file__).resolve().parent


@dataclass
class CaseResult:
    id: str
    expected: int
    reported: int
    true_positives: int
    category_matches: int
    missed: list[str] = field(default_factory=list)
    false_positives: list[str] = field(default_factory=list)
    error: str | None = None
    seconds: float = 0.0


@dataclass
class Report:
    reviewer: str
    cases: list[CaseResult]

    @property
    def tp(self) -> int:
        return sum(c.true_positives for c in self.cases)

    @property
    def expected(self) -> int:
        return sum(c.expected for c in self.cases)

    @property
    def reported(self) -> int:
        return sum(c.reported for c in self.cases)

    @property
    def recall(self) -> float:
        return self.tp / self.expected if self.expected else 1.0

    @property
    def precision(self) -> float:
        return self.tp / self.reported if self.reported else 1.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "reviewer": self.reviewer,
            "summary": {
                "cases": len(self.cases), "expected_bugs": self.expected, "reported_findings": self.reported,
                "true_positives": self.tp, "recall": round(self.recall, 4), "precision": round(self.precision, 4),
                "f1": round(self.f1, 4),
                "category_accuracy": (
                    round(sum(c.category_matches for c in self.cases) / self.tp, 4) if self.tp else None
                ),
            },
            "cases": [asdict(c) for c in self.cases],
        }


def score_case(case: dict[str, Any], findings: list[FindingDraft], tolerance: int) -> CaseResult:
    bugs = case["bugs"]
    unmatched = list(range(len(bugs)))
    tp = cat = 0
    fps: list[str] = []
    for f in findings:
        hit = next((i for i in unmatched
                    if bugs[i]["file"] == f.file
                    and bugs[i]["lines"][0] - tolerance <= f.line <= bugs[i]["lines"][1] + tolerance), None)
        if hit is None:
            fps.append(f"{f.file}:{f.line} {f.title}")
            continue
        unmatched.remove(hit)
        tp += 1
        cat += int(bugs[hit]["category"] == f.category)
    return CaseResult(
        id=case["id"], expected=len(bugs), reported=len(findings), true_positives=tp, category_matches=cat,
        missed=[f"{bugs[i]['file']}:{bugs[i]['lines'][0]} {bugs[i]['note']}" for i in unmatched],
        false_positives=fps,
    )


def load_spec(cases_file: Path = EVAL_DIR / "cases.json") -> dict[str, Any]:
    """Load the case list and inline each diff's text (file I/O stays out of the event loop)."""
    spec: dict[str, Any] = json.loads(cases_file.read_text(encoding="utf-8"))
    for case in spec["cases"]:
        case["diff_text"] = (cases_file.parent / case["diff"]).read_text(encoding="utf-8")
    return spec


async def run_case(reviewer: ReviewerLLM, case: dict[str, Any], tolerance: int) -> CaseResult:
    diff = parse_unified_diff(case["diff_text"])
    tools = ReviewToolbox(diff, [], "eval", case["id"], MemoryVectorIndex(), HashingEmbedder())
    findings: list[FindingDraft] = []
    error: str | None = None
    started = time.perf_counter()
    async for ev in reviewer.review(ReviewRequest(review_id=case["id"], title=case["id"], diff=diff), tools):
        if isinstance(ev, FindingReported):
            findings.append(ev.finding)
        elif isinstance(ev, ReviewFailed):
            error = f"{ev.reason}: {ev.message}"
    result = score_case(case, findings, tolerance)
    result.error = error
    result.seconds = round(time.perf_counter() - started, 3)
    return result


async def run_eval(reviewer: ReviewerLLM, spec: dict[str, Any] | None = None) -> Report:
    spec = spec or load_spec()
    results = [await run_case(reviewer, c, int(spec["tolerance"])) for c in spec["cases"]]
    return Report(reviewer=reviewer.name, cases=results)


def _build_reviewer(live: bool, effort: str) -> ReviewerLLM:
    if live:
        from app.adapters.llm_claude import ClaudeReviewer

        return ClaudeReviewer(effort=effort)
    from app.adapters.llm_fake import FakeReviewer

    return FakeReviewer(delay_ms=0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="use Claude instead of the fake reviewer (costs money)")
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--min-recall", type=float, default=0.0)
    ap.add_argument("--min-precision", type=float, default=0.0)
    ap.add_argument("--out", type=Path, default=None, help="write the JSON report here")
    args = ap.parse_args(argv)

    reviewer = _build_reviewer(args.live, args.effort)

    spec = load_spec()

    async def _go() -> Report:
        try:
            return await run_eval(reviewer, spec)
        finally:
            await reviewer.close()

    report = asyncio.run(_go())
    data = report.to_dict()
    for c in report.cases:
        status = "ERROR " + c.error if c.error else ""
        print(f"{c.id:<28} expected={c.expected} reported={c.reported} tp={c.true_positives} {status}")
        for m in c.missed:
            print(f"    missed: {m}")
        for fp in c.false_positives:
            print(f"    false positive: {fp}")
    s = data["summary"]
    print(f"\nreviewer={report.reviewer} recall={s['recall']:.3f} precision={s['precision']:.3f} f1={s['f1']:.3f} "
          f"({s['true_positives']}/{s['expected_bugs']} bugs found, {s['reported_findings']} findings)")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, indent=2), encoding="utf-8")
    failed = report.recall < args.min_recall or report.precision < args.min_precision
    if failed:
        print(f"FAIL: thresholds recall>={args.min_recall} precision>={args.min_precision}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
