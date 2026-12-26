"""Business logic API for reviews and findings, and orchestration of the AI agent service.

Lifecycle: ``create`` (validate input, reserve quota, persist as ``pending``) ->
``events`` (claim ``pending`` -> ``running`` exactly once, run the agent in a background
task, stream events) -> ``completed`` or ``failed`` (failed reviews are refunded).
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update

from app.adapters.github import PullRequestFetchError, parse_pr_url
from app.adapters.vectors import HashingEmbedder
from app.agent.tools import ReviewToolbox
from app.db.models import Finding, FollowUp, Project, Review, new_id, utcnow
from app.db.session import Database
from app.domain.diff import DiffParseError, ParsedDiff, parse_unified_diff
from app.domain.models import (
    METRIC_FOLLOWUPS,
    METRIC_REVIEWS,
    PLANS,
    FindingDraft,
    FindingReported,
    ReviewFailed,
    ReviewFinished,
    ReviewStatus,
    Severity,
    TextDelta,
    ToolCalled,
)
from app.errors import BadRequest, NotFound, PayloadTooLarge, Unprocessable
from app.observability import FINDINGS, LLM_TOKENS, REVIEW_DURATION, REVIEWS, TOOL_CALLS, log
from app.ports import DiffFetcher, FollowUpRequest, ReviewerLLM, ReviewRequest, VectorIndex
from app.services import audit
from app.services.billing import BillingService
from app.services.hub import Event, ReviewHub, ReviewRun
from app.services.workspace import OrgContext

SOURCES = {"paste", "upload", "github"}
MAX_QUESTION_LEN = 2000
POLL_INTERVAL_S = 1.0
POLL_MAX_S = 30 * 60
# Longer than any healthy run (8 model turns x 600 s timeout). A review still "running" after
# this lost its server process and will never finish on its own.
STALE_RUN_S = 90 * 60


def finding_to_dict(f: Finding, similar: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "id": f.id, "review_id": f.review_id, "file": f.file, "line": f.line, "end_line": f.end_line,
        "severity": f.severity, "category": f.category, "title": f.title, "explanation": f.explanation,
        "suggestion": f.suggestion, "line_verified": f.line_verified, "similar": similar or [],
    }


def _sort_findings(findings: list[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: (Severity(f.severity).rank, f.file, f.line))


class ReviewService:
    def __init__(self, db: Database, llm: ReviewerLLM, billing: BillingService, index: VectorIndex,
                 embedder: HashingEmbedder, fetcher: DiffFetcher, hub: ReviewHub) -> None:
        self._db = db
        self._llm = llm
        self._billing = billing
        self._index = index
        self._embedder = embedder
        self._fetcher = fetcher
        self.hub = hub

    # ------------------------------------------------------------------ create / read

    async def create(self, ctx: OrgContext, *, title: str, source: str, diff_text: str | None = None,
                     pr_url: str | None = None, project_id: str | None = None) -> Review:
        if source not in SOURCES:
            raise BadRequest(f"source must be one of {sorted(SOURCES)}")
        source_ref: str | None = None
        if source == "github":
            if not pr_url:
                raise BadRequest("pr_url is required for source=github")
            try:
                owner, repo, number = parse_pr_url(pr_url)
                diff_text = await self._fetcher.fetch_pr_diff(owner, repo, number)
            except PullRequestFetchError as exc:
                raise Unprocessable(str(exc)) from None
            source_ref = f"https://github.com/{owner}/{repo}/pull/{number}"
            title = title.strip() or f"{owner}/{repo}#{number}"
        if not diff_text or not diff_text.strip():
            raise BadRequest("the diff is empty")

        plan = PLANS[ctx.plan_id]
        size = len(diff_text.encode())
        if size > plan.max_diff_kb * 1024:
            raise PayloadTooLarge(
                f"diff is {size // 1024} KB; the {plan.name} plan reviews diffs up to {plan.max_diff_kb} KB",
                details={"limit_kb": plan.max_diff_kb},
            )
        try:
            parsed = parse_unified_diff(diff_text)
        except DiffParseError as exc:
            raise Unprocessable(str(exc)) from None

        if project_id:
            async with self._db.session() as s:
                ok = await s.scalar(select(Project.id).where(Project.id == project_id,
                                                             Project.org_id == ctx.org_id))
            if ok is None:
                raise NotFound("project not found")

        review_id = new_id()
        # Reserve first: if the quota is used up nothing is persisted.
        await self._billing.reserve(ctx.org_id, METRIC_REVIEWS, 1, ref_id=review_id)
        review = Review(
            id=review_id, org_id=ctx.org_id, project_id=project_id, created_by=ctx.user_id,
            title=(title.strip() or "Untitled review")[:300], source=source, source_ref=source_ref,
            diff_text=diff_text, diff_sha256=hashlib.sha256(diff_text.encode()).hexdigest(),
            files_changed=len(parsed.files), status=ReviewStatus.pending.value,
        )
        try:
            async with self._db.session() as s, s.begin():
                s.add(review)
                audit.record(s, "review.created", org_id=ctx.org_id, actor_user_id=ctx.user_id,
                             target_type="review", target_id=review_id,
                             details={"source": source, "files": len(parsed.files), "bytes": size})
        except Exception:
            await self._billing.refund(ctx.org_id, METRIC_REVIEWS, 1, ref_id=review_id)
            raise
        return review

    async def _load(self, ctx: OrgContext, review_id: str) -> Review:
        async with self._db.session() as s:
            r = await s.scalar(select(Review).where(Review.id == review_id, Review.org_id == ctx.org_id))
        if r is None:
            raise NotFound("review not found")  # also for other tenants' ids: no existence oracle
        return r

    async def list_reviews(self, ctx: OrgContext, limit: int = 20, offset: int = 0,
                   project_id: str | None = None) -> tuple[list[tuple[Review, int]], int]:
        async with self._db.session() as s:
            base = select(Review).where(Review.org_id == ctx.org_id)
            if project_id:
                base = base.where(Review.project_id == project_id)
            total = await s.scalar(select(func.count()).select_from(base.subquery())) or 0
            counts = (select(Finding.review_id, func.count().label("n"))
                      .where(Finding.org_id == ctx.org_id).group_by(Finding.review_id).subquery())
            rows = await s.execute(
                base.add_columns(func.coalesce(counts.c.n, 0))
                .outerjoin(counts, counts.c.review_id == Review.id)
                .order_by(Review.created_at.desc()).limit(min(limit, 100)).offset(offset)
            )
            return [(r, int(n)) for r, n in rows], int(total)

    async def get(self, ctx: OrgContext, review_id: str) -> tuple[Review, list[Finding]]:
        review = await self._load(ctx, review_id)
        async with self._db.session() as s:
            findings = list(await s.scalars(
                select(Finding).where(Finding.review_id == review_id, Finding.org_id == ctx.org_id)
            ))
        return review, _sort_findings(findings)

    # ------------------------------------------------------------------ run + stream

    async def events(self, ctx: OrgContext, review_id: str) -> AsyncIterator[Event]:
        await self.fail_stale(review_id)
        review = await self._load(ctx, review_id)
        if review.status == ReviewStatus.pending.value and await self._claim(review_id, ctx.org_id):
            self.hub.start(review_id, lambda run: self._run(run, review, ctx))
        run = self.hub.get(review_id)
        if run is not None:
            async for ev in self.hub.subscribe(run):
                yield ev
            return
        async for ev in self._snapshot_and_poll(ctx, review_id):
            yield ev

    async def _claim(self, review_id: str, org_id: str) -> bool:
        async with self._db.session() as s, s.begin():
            res = await s.execute(
                update(Review)
                .where(Review.id == review_id, Review.org_id == org_id,
                       Review.status == ReviewStatus.pending.value)
                .values(status=ReviewStatus.running.value, started_at=utcnow())
            )
            return getattr(res, "rowcount", 0) == 1

    async def fail_stale(self, review_id: str | None = None) -> int:
        """Fail and refund reviews orphaned by a crashed server process (one, or all)."""
        q = select(Review).where(Review.status == ReviewStatus.running.value,
                                 Review.started_at < utcnow() - timedelta(seconds=STALE_RUN_S))
        if review_id is not None:
            q = q.where(Review.id == review_id)
        async with self._db.session() as s:
            stale = [r for r in await s.scalars(q) if self.hub.get(r.id) is None]
        failure = ReviewFailed("interrupted", "the server stopped while this review was running")
        for r in stale:
            await self._fail(r, r.created_by, failure, r.summary)
        return len(stale)

    async def _snapshot_and_poll(self, ctx: OrgContext, review_id: str) -> AsyncIterator[Event]:
        seen: set[str] = set()
        started = time.monotonic()
        first = True
        while True:
            review, findings = await self.get(ctx, review_id)
            if first:
                yield {"event": "status", "data": {"status": review.status}}
                if review.summary:
                    yield {"event": "token", "data": {"text": review.summary}}
                first = False
            for f in findings:
                if f.id not in seen:
                    seen.add(f.id)
                    yield {"event": "finding", "data": finding_to_dict(f)}
            if review.status in (ReviewStatus.completed.value, ReviewStatus.failed.value):
                yield self._terminal_event(review, len(findings))
                return
            if time.monotonic() - started > POLL_MAX_S:
                yield {"event": "error", "data": {"reason": "timeout", "message": "review is still running"}}
                return
            await asyncio.sleep(POLL_INTERVAL_S)

    @staticmethod
    def _terminal_event(review: Review, n_findings: int) -> Event:
        if review.status == ReviewStatus.failed.value:
            return {"event": "error", "data": {"reason": "failed", "message": review.error or "review failed"}}
        return {"event": "done", "data": {
            "status": review.status, "model": review.model, "stop_reason": review.stop_reason,
            "findings": n_findings, "input_tokens": review.input_tokens, "output_tokens": review.output_tokens,
        }}

    async def _rules_for(self, review: Review) -> list[str]:
        if not review.project_id:
            return []
        async with self._db.session() as s:
            rules = await s.scalar(select(Project.rules).where(Project.id == review.project_id,
                                                               Project.org_id == review.org_id))
        return list(rules or [])

    async def _run(self, run: ReviewRun, review: Review, ctx: OrgContext) -> None:
        started = time.monotonic()
        provider = self._llm.name
        summary: list[str] = []
        n_findings = 0
        finished: ReviewFinished | None = None
        failure: ReviewFailed | None = None
        run.publish({"event": "status", "data": {"status": "running"}})
        try:
            diff = parse_unified_diff(review.diff_text)
            rules = await self._rules_for(review)
            toolbox = ReviewToolbox(diff, rules, review.org_id, review.id, self._index, self._embedder)
            req = ReviewRequest(review_id=review.id, title=review.title, diff=diff, rules=rules)
            async for ev in self._llm.review(req, toolbox):
                if isinstance(ev, TextDelta):
                    summary.append(ev.text)
                    run.publish({"event": "token", "data": {"text": ev.text}})
                elif isinstance(ev, ToolCalled):
                    TOOL_CALLS.labels(ev.name).inc()
                    run.publish({"event": "tool", "data": {"name": ev.name, "summary": ev.summary}})
                elif isinstance(ev, FindingReported):
                    n_findings += 1
                    run.publish({"event": "finding", "data": await self._persist_finding(review, diff, ev.finding)})
                elif isinstance(ev, ReviewFinished):
                    finished = ev
                elif isinstance(ev, ReviewFailed):
                    failure = ev
                    break
            if finished is None and failure is None:
                failure = ReviewFailed("provider_error", "the reviewer ended without finishing")
        except asyncio.CancelledError:
            failure = ReviewFailed("cancelled", "the review was cancelled (server shutdown)")
            await self._fail(review, ctx.user_id, failure, "".join(summary))
            raise
        except Exception as exc:  # never leave a review stuck in "running"
            log.exception("review_crashed", review_id=review.id)
            failure = ReviewFailed("internal_error", f"internal error: {type(exc).__name__}")

        REVIEW_DURATION.labels(provider).observe(time.monotonic() - started)
        if failure is not None:
            await self._fail(review, ctx.user_id, failure, "".join(summary))
            run.publish({"event": "error", "data": {"reason": failure.reason, "message": failure.message}})
            return
        assert finished is not None
        await self._complete(review, ctx, finished, "".join(summary).strip(), n_findings)
        run.publish({"event": "done", "data": {
            "status": "completed", "model": finished.model, "stop_reason": finished.stop_reason,
            "truncated": finished.truncated, "findings": n_findings,
            "input_tokens": finished.input_tokens, "output_tokens": finished.output_tokens,
        }})

    async def _persist_finding(self, review: Review, diff: ParsedDiff, d: FindingDraft) -> dict[str, Any]:
        vector = self._embedder.embed(f"{d.category} {d.title} {d.explanation}")
        similar = await self._index.search(review.org_id, vector, 3, exclude_review=review.id)
        f = Finding(
            review_id=review.id, org_id=review.org_id, file=d.file, line=d.line, end_line=d.end_line,
            severity=d.severity.value, category=d.category, title=d.title, explanation=d.explanation,
            suggestion=d.suggestion, line_verified=diff.locate(d.file, d.line),
        )
        async with self._db.session() as s, s.begin():
            s.add(f)
        await self._index.add(review.org_id, f.id, review.id, vector,
                              {"title": d.title, "file": d.file, "severity": d.severity.value})
        FINDINGS.labels(d.severity.value).inc()
        return finding_to_dict(f, [s.__dict__ for s in similar])

    async def _complete(self, review: Review, ctx: OrgContext, fin: ReviewFinished, summary: str,
                        n: int) -> None:
        async with self._db.session() as s, s.begin():
            await s.execute(update(Review).where(Review.id == review.id).values(
                status=ReviewStatus.completed.value, summary=summary, model=fin.model,
                stop_reason=fin.stop_reason, input_tokens=fin.input_tokens, output_tokens=fin.output_tokens,
                completed_at=utcnow(),
            ))
            audit.record(s, "review.completed", org_id=review.org_id, actor_user_id=ctx.user_id,
                         target_type="review", target_id=review.id,
                         details={"findings": n, "model": fin.model, "stop_reason": fin.stop_reason,
                                  "truncated": fin.truncated})
        REVIEWS.labels("completed", self._llm.name).inc()
        LLM_TOKENS.labels("input").inc(fin.input_tokens)
        LLM_TOKENS.labels("output").inc(fin.output_tokens)
        LLM_TOKENS.labels("cache_read").inc(fin.cache_read_input_tokens)

    async def _fail(self, review: Review, user_id: str, failure: ReviewFailed, summary: str) -> None:
        async with self._db.session() as s, s.begin():
            res = await s.execute(
                update(Review)
                .where(Review.id == review.id, Review.status == ReviewStatus.running.value)
                .values(status=ReviewStatus.failed.value, error=failure.message, stop_reason=failure.reason,
                        summary=summary.strip(), completed_at=utcnow())
            )
            if getattr(res, "rowcount", 0) != 1:
                return  # another process already closed this review: do not refund twice
            audit.record(s, "review.failed", org_id=review.org_id, actor_user_id=user_id,
                         target_type="review", target_id=review.id, details={"reason": failure.reason})
        await self._billing.refund(review.org_id, METRIC_REVIEWS, 1, ref_id=review.id)
        REVIEWS.labels("failed", self._llm.name).inc()

    # ------------------------------------------------------------------ follow-ups

    async def ask(self, ctx: OrgContext, review_id: str, finding_id: str, question: str) -> AsyncIterator[Event]:
        question = question.strip()
        if not question or len(question) > MAX_QUESTION_LEN:
            raise BadRequest(f"question must be 1-{MAX_QUESTION_LEN} characters")
        review = await self._load(ctx, review_id)
        async with self._db.session() as s:
            f = await s.scalar(select(Finding).where(Finding.id == finding_id, Finding.review_id == review_id,
                                                     Finding.org_id == ctx.org_id))
            prior = list(await s.scalars(
                select(FollowUp).where(FollowUp.finding_id == finding_id, FollowUp.org_id == ctx.org_id)
                .order_by(FollowUp.created_at.desc()).limit(4)
            ))
        if f is None:
            raise NotFound("finding not found")
        await self._billing.reserve(ctx.org_id, METRIC_FOLLOWUPS, 1, ref_id=finding_id)
        return self._answer(ctx, review, f, question, prior)

    async def _answer(self, ctx: OrgContext, review: Review, f: Finding, question: str,
                      prior: list[FollowUp]) -> AsyncIterator[Event]:
        draft = FindingDraft(file=f.file, line=f.line, severity=Severity(f.severity), category=f.category,
                             title=f.title, explanation=f.explanation, suggestion=f.suggestion)
        try:
            context = parse_unified_diff(review.diff_text).context(f.file, f.line - 15, f.line + 15)
        except (DiffParseError, KeyError):
            context = ""
        req = FollowUpRequest(finding=draft, diff_context=context, question=question,
                              history=[{"question": p.question, "answer": p.answer} for p in reversed(prior)])
        answer: list[str] = []
        completed = False
        try:
            async for ev in self._llm.follow_up(req):
                if isinstance(ev, TextDelta):
                    answer.append(ev.text)
                    yield {"event": "token", "data": {"text": ev.text}}
                elif isinstance(ev, ReviewFailed):
                    yield {"event": "error", "data": {"reason": ev.reason, "message": ev.message}}
                    break
                elif isinstance(ev, ReviewFinished):
                    completed = True
            if completed:
                fu = FollowUp(finding_id=f.id, org_id=ctx.org_id, user_id=ctx.user_id, question=question,
                              answer="".join(answer))
                async with self._db.session() as s, s.begin():
                    s.add(fu)
                    audit.record(s, "finding.followup", org_id=ctx.org_id, actor_user_id=ctx.user_id,
                                 target_type="finding", target_id=f.id)
                yield {"event": "done", "data": {"id": fu.id}}
        finally:
            if not completed:
                await self._billing.refund(ctx.org_id, METRIC_FOLLOWUPS, 1, ref_id=f.id)

    async def followups(self, ctx: OrgContext, review_id: str, finding_id: str) -> list[FollowUp]:
        await self._load(ctx, review_id)
        async with self._db.session() as s:
            return list(await s.scalars(
                select(FollowUp).join(Finding, Finding.id == FollowUp.finding_id)
                .where(FollowUp.finding_id == finding_id, FollowUp.org_id == ctx.org_id,
                       Finding.review_id == review_id)
                .order_by(FollowUp.created_at)
            ))

    # ------------------------------------------------------------------ dashboard

    async def stats(self, ctx: OrgContext, days: int = 30) -> dict[str, Any]:
        since = datetime.now(UTC) - timedelta(days=days)
        async with self._db.session() as s:
            by_status = {str(k): int(v) for k, v in (await s.execute(
                select(Review.status, func.count()).where(Review.org_id == ctx.org_id, Review.created_at >= since)
                .group_by(Review.status)
            )).all()}
            by_sev = {str(k): int(v) for k, v in (await s.execute(
                select(Finding.severity, func.count()).where(Finding.org_id == ctx.org_id,
                                                             Finding.created_at >= since)
                .group_by(Finding.severity)
            )).all()}
        return {
            "window_days": days,
            "reviews_by_status": by_status,
            "findings_by_severity": {s.value: int(by_sev.get(s.value, 0)) for s in Severity},
        }
