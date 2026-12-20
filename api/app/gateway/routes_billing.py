"""Billing routes: plans, usage, checkout, provider webhook, and the demo-mode checkout."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.adapters.billing_fake import FakeBillingProvider
from app.container import Container
from app.domain.models import PLANS, Plan, Role
from app.errors import Forbidden, NotFound
from app.gateway.schemas import CheckoutIn, CheckoutOut, FakeCompleteIn, MetricOut, PlanOut, UsageOut
from app.gateway.security import container, org_context
from app.services.workspace import OrgContext

router = APIRouter(prefix="/api/v1", tags=["billing"])


def _plan_out(p: Plan) -> PlanOut:
    return PlanOut(id=p.id, name=p.name, monthly_price_usd=p.monthly_price_usd,
                   reviews_per_month=p.reviews_per_month, followups_per_month=p.followups_per_month,
                   requests_per_minute=p.requests_per_minute, max_diff_kb=p.max_diff_kb,
                   max_seats=p.max_seats, features=list(p.features))


@router.get("/billing/plans", response_model=list[PlanOut])
async def plans() -> list[PlanOut]:
    return [_plan_out(p) for p in PLANS.values()]


@router.get("/usage", response_model=UsageOut)
async def usage(ctx: OrgContext = Depends(org_context), c: Container = Depends(container)) -> UsageOut:
    u = await c.billing.usage(ctx.org_id)
    r, f = u.metrics["reviews"], u.metrics["followups"]
    return UsageOut(
        plan=_plan_out(u.plan), period=u.period, resets_at=u.resets_at,
        reviews=MetricOut(used=r.used, limit=r.limit, remaining=r.remaining),
        followups=MetricOut(used=f.used, limit=f.limit, remaining=f.remaining),
    )


@router.post("/billing/checkout", response_model=CheckoutOut)
async def checkout(body: CheckoutIn, ctx: OrgContext = Depends(org_context),
                   c: Container = Depends(container)) -> CheckoutOut:
    ctx.require(Role.admin)
    url = await c.billing.start_checkout(ctx.org_id, ctx.user_id, ctx.email, body.plan)
    return CheckoutOut(url=url)


@router.post("/billing/webhook")
async def webhook(request: Request, c: Container = Depends(container)) -> dict[str, str]:
    """Provider webhook. Authenticated by signature only; always verify before parsing."""
    payload = await request.body()
    outcome = await c.billing.handle_webhook(payload, request.headers.get("stripe-signature"))
    return {"status": outcome}


@router.post("/billing/fake/complete")
async def fake_complete(body: FakeCompleteIn, ctx: OrgContext = Depends(org_context),
                        c: Container = Depends(container)) -> dict[str, str]:
    """Demo mode only: simulate the provider confirming a test checkout. Builds a signed
    ``checkout.session.completed`` event and sends it through the real webhook handler."""
    provider = c.billing_provider
    if not isinstance(provider, FakeBillingProvider):
        raise NotFound("not available")
    ctx.require(Role.admin)
    session = provider.sessions.get(body.session_id)
    if session is None:
        raise NotFound("checkout session not found or already completed")
    if session["org_id"] != ctx.org_id:
        raise Forbidden("checkout session belongs to another organization")
    payload, signature = provider.build_completed_event(body.session_id)
    return {"status": await c.billing.handle_webhook(payload, signature)}
