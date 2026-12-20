"""Business-logic routes: org members, audit log, projects, reviews, findings, dashboard."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import StreamingResponse

from app.container import Container
from app.db.models import Finding, Review
from app.domain.models import Role
from app.errors import PayloadTooLarge, Unprocessable
from app.gateway.schemas import (
    AskIn,
    AuditOut,
    FindingOut,
    FollowUpOut,
    MemberIn,
    MemberOut,
    ProjectIn,
    ProjectOut,
    ReviewDetailOut,
    ReviewIn,
    ReviewListOut,
    ReviewSummaryOut,
    RulesIn,
)
from app.gateway.security import container, org_context
from app.gateway.sse import sse_response
from app.services import audit
from app.services.reviews import finding_to_dict
from app.services.workspace import OrgContext

router = APIRouter(prefix="/api/v1")


def _summary(r: Review, n: int) -> ReviewSummaryOut:
    return ReviewSummaryOut(
        id=r.id, title=r.title, source=r.source, source_ref=r.source_ref, status=r.status,
        files_changed=r.files_changed, findings=n, project_id=r.project_id, created_at=r.created_at,
        completed_at=r.completed_at,
    )


def _detail(r: Review, findings: list[Finding]) -> ReviewDetailOut:
    base = _summary(r, len(findings)).model_dump()
    return ReviewDetailOut(
        **base, summary=r.summary, model=r.model, stop_reason=r.stop_reason, error=r.error,
        input_tokens=r.input_tokens, output_tokens=r.output_tokens, diff=r.diff_text,
        findings_list=[FindingOut.model_validate(finding_to_dict(f)) for f in findings],
    )


# ------------------------------------------------------------------ org


@router.get("/org/members", response_model=list[MemberOut], tags=["org"])
async def members(ctx: OrgContext = Depends(org_context), c: Container = Depends(container)) -> list[MemberOut]:
    return [MemberOut(user_id=u, email=e, role=r) for u, e, r in await c.workspace.list_members(ctx)]


@router.post("/org/members", status_code=201, tags=["org"])
async def add_member(body: MemberIn, ctx: OrgContext = Depends(org_context),
                     c: Container = Depends(container)) -> dict[str, str]:
    await c.workspace.add_member(ctx, body.email, Role(body.role))
    return {"status": "added"}


@router.get("/org/audit", response_model=list[AuditOut], tags=["org"])
async def audit_log(ctx: OrgContext = Depends(org_context), c: Container = Depends(container)) -> list[AuditOut]:
    ctx.require(Role.admin)
    async with c.db.session() as s:
        rows = await audit.list_for_org(s, ctx.org_id)
    return [AuditOut(id=a.id, action=a.action, actor_user_id=a.actor_user_id, target_type=a.target_type,
                     target_id=a.target_id, details=a.details, created_at=a.created_at) for a in rows]


# ------------------------------------------------------------------ projects


@router.get("/projects", response_model=list[ProjectOut], tags=["projects"])
async def list_projects(ctx: OrgContext = Depends(org_context),
                        c: Container = Depends(container)) -> list[ProjectOut]:
    return [ProjectOut(id=p.id, name=p.name, rules=p.rules, created_at=p.created_at)
            for p in await c.workspace.list_projects(ctx)]


@router.post("/projects", response_model=ProjectOut, status_code=201, tags=["projects"])
async def create_project(body: ProjectIn, ctx: OrgContext = Depends(org_context),
                         c: Container = Depends(container)) -> ProjectOut:
    p = await c.workspace.create_project(ctx, body.name, body.rules)
    return ProjectOut(id=p.id, name=p.name, rules=p.rules, created_at=p.created_at)


@router.get("/projects/{project_id}", response_model=ProjectOut, tags=["projects"])
async def get_project(project_id: str, ctx: OrgContext = Depends(org_context),
                      c: Container = Depends(container)) -> ProjectOut:
    p = await c.workspace.get_project(ctx, project_id)
    return ProjectOut(id=p.id, name=p.name, rules=p.rules, created_at=p.created_at)


@router.put("/projects/{project_id}/rules", response_model=ProjectOut, tags=["projects"])
async def update_rules(project_id: str, body: RulesIn, ctx: OrgContext = Depends(org_context),
                       c: Container = Depends(container)) -> ProjectOut:
    p = await c.workspace.update_rules(ctx, project_id, body.rules)
    return ProjectOut(id=p.id, name=p.name, rules=p.rules, created_at=p.created_at)


# ------------------------------------------------------------------ reviews


@router.post("/reviews", response_model=ReviewSummaryOut, status_code=201, tags=["reviews"])
async def create_review(body: ReviewIn, ctx: OrgContext = Depends(org_context),
                        c: Container = Depends(container)) -> ReviewSummaryOut:
    r = await c.reviews.create(ctx, title=body.title, source=body.source, diff_text=body.diff,
                               pr_url=body.pr_url, project_id=body.project_id)
    return _summary(r, 0)


@router.post("/reviews/upload", response_model=ReviewSummaryOut, status_code=201, tags=["reviews"])
async def upload_review(
    file: UploadFile = File(...),
    title: str = Form(""),
    project_id: str | None = Form(None),
    ctx: OrgContext = Depends(org_context),
    c: Container = Depends(container),
) -> ReviewSummaryOut:
    limit = c.settings.max_diff_bytes_hard
    raw = await file.read(limit + 1)
    if len(raw) > limit:
        raise PayloadTooLarge("patch file is too large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Unprocessable("patch file must be UTF-8 text") from None
    r = await c.reviews.create(ctx, title=title or (file.filename or "Uploaded patch"), source="upload",
                               diff_text=text, project_id=project_id or None)
    return _summary(r, 0)


@router.get("/reviews", response_model=ReviewListOut, tags=["reviews"])
async def list_reviews(limit: int = 20, offset: int = 0, project_id: str | None = None,
                       ctx: OrgContext = Depends(org_context), c: Container = Depends(container)) -> ReviewListOut:
    rows, total = await c.reviews.list_reviews(ctx, limit=max(1, limit), offset=max(0, offset), project_id=project_id)
    return ReviewListOut(items=[_summary(r, n) for r, n in rows], total=total)


@router.get("/reviews/{review_id}", response_model=ReviewDetailOut, tags=["reviews"])
async def get_review(review_id: str, ctx: OrgContext = Depends(org_context),
                     c: Container = Depends(container)) -> ReviewDetailOut:
    r, findings = await c.reviews.get(ctx, review_id)
    return _detail(r, findings)


@router.get("/reviews/{review_id}/events", tags=["reviews"])
async def review_events(review_id: str, ctx: OrgContext = Depends(org_context),
                        c: Container = Depends(container)) -> StreamingResponse:
    """SSE stream. The first connection to a ``pending`` review starts it (it was created
    and paid for by a CSRF-protected POST); later connections replay and follow it."""
    events = c.reviews.events(ctx, review_id)
    first = await anext(events)  # surface 404s as normal HTTP errors, before the stream starts

    async def chain() -> AsyncIterator[dict[str, Any]]:
        yield first
        async for ev in events:
            yield ev

    return sse_response(chain())


@router.post("/reviews/{review_id}/findings/{finding_id}/ask", tags=["reviews"])
async def ask(review_id: str, finding_id: str, body: AskIn, ctx: OrgContext = Depends(org_context),
              c: Container = Depends(container)) -> StreamingResponse:
    return sse_response(await c.reviews.ask(ctx, review_id, finding_id, body.question))


@router.get("/reviews/{review_id}/findings/{finding_id}/followups", response_model=list[FollowUpOut],
            tags=["reviews"])
async def followups(review_id: str, finding_id: str, ctx: OrgContext = Depends(org_context),
                    c: Container = Depends(container)) -> list[FollowUpOut]:
    return [FollowUpOut(id=f.id, question=f.question, answer=f.answer, created_at=f.created_at)
            for f in await c.reviews.followups(ctx, review_id, finding_id)]


@router.get("/dashboard/stats", tags=["dashboard"])
async def stats(ctx: OrgContext = Depends(org_context), c: Container = Depends(container)) -> dict[str, object]:
    return await c.reviews.stats(ctx)
