"""Billing service: plans, usage metering, atomic quota enforcement, checkout, webhooks.

Quota atomicity
---------------
``reserve`` increments the usage counter with a single conditional statement::

    UPDATE usage_counters SET used = used + :n
    WHERE org_id = :org AND metric = :m AND period = :p AND used + :n <= :limit
    RETURNING used

The check and the increment are one statement, so the database serializes concurrent
reservations on the row (row lock in Postgres, write lock in SQLite). No read-then-write
window exists, so N concurrent requests against a quota with k units left produce exactly
k successes. ``tests/test_quota.py`` runs that race. A review that fails is refunded.

Webhook idempotency
-------------------
Providers deliver at least once. Each event's provider id is inserted into
``billing_events`` (unique) in the same transaction as its effect. A redelivery, even a
concurrent one, hits the unique constraint, rolls back, and is acknowledged as a duplicate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BillingEventRecord, Org, UsageCounter, UsageEvent
from app.db.session import Database
from app.domain.models import METRIC_FOLLOWUPS, METRIC_REVIEWS, PLANS, Plan, plan_limit
from app.errors import BadRequest, NotFound, QuotaExceeded
from app.observability import QUOTA_REJECTIONS, WEBHOOK_EVENTS, log
from app.ports import BillingEvent, BillingProvider
from app.services import audit

PAID_PLANS = {"pro", "team"}
ACTIVE_SUB_STATUSES = {"active", "trialing"}
ENDED_SUB_STATUSES = {"canceled", "unpaid", "incomplete_expired"}


def current_period(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y%m")


def period_reset(period: str) -> datetime:
    year, month = int(period[:4]), int(period[4:])
    return datetime(year + (month == 12), 1 if month == 12 else month + 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class MetricUsage:
    metric: str
    used: int
    limit: int

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)


@dataclass(frozen=True)
class UsageSummary:
    plan: Plan
    period: str
    resets_at: datetime
    metrics: dict[str, MetricUsage]


class BillingService:
    def __init__(self, db: Database, provider: BillingProvider, public_web_url: str) -> None:
        self._db = db
        self.provider = provider
        self._web = public_web_url.rstrip("/")

    # ------------------------------------------------------------------ metering

    async def _ensure_counter(self, s: AsyncSession, org_id: str, metric: str, period: str) -> None:
        values = {"org_id": org_id, "metric": metric, "period": period, "used": 0}
        if self._db.dialect == "postgresql":
            stmt: Any = pg_insert(UsageCounter).values(**values).on_conflict_do_nothing()
        else:
            stmt = sqlite_insert(UsageCounter).values(**values).on_conflict_do_nothing()
        await s.execute(stmt)

    async def reserve(self, org_id: str, metric: str, amount: int = 1, ref_id: str | None = None) -> int:
        """Atomically consume ``amount`` units or raise ``QuotaExceeded``. Returns new usage."""
        period = current_period()
        async with self._db.session() as s, s.begin():
            org = await s.get(Org, org_id)
            if org is None:
                raise NotFound("organization not found")
            limit = plan_limit(PLANS[org.plan_id], metric)
            await self._ensure_counter(s, org_id, metric, period)
            result = await s.execute(
                update(UsageCounter)
                .where(
                    UsageCounter.org_id == org_id,
                    UsageCounter.metric == metric,
                    UsageCounter.period == period,
                    UsageCounter.used + amount <= limit,
                )
                .values(used=UsageCounter.used + amount)
                .returning(UsageCounter.used)
            )
            row = result.first()
            if row is None:
                QUOTA_REJECTIONS.labels(metric).inc()
                raise QuotaExceeded(
                    f"monthly {metric} quota of the {PLANS[org.plan_id].name} plan is used up",
                    details={"metric": metric, "limit": limit, "plan": org.plan_id},
                )
            s.add(UsageEvent(org_id=org_id, metric=metric, period=period, delta=amount,
                             reason="reserve", ref_id=ref_id))
            return int(row[0])

    async def refund(self, org_id: str, metric: str, amount: int = 1, ref_id: str | None = None) -> None:
        period = current_period()
        async with self._db.session() as s, s.begin():
            await s.execute(
                update(UsageCounter)
                .where(UsageCounter.org_id == org_id, UsageCounter.metric == metric,
                       UsageCounter.period == period, UsageCounter.used >= amount)
                .values(used=UsageCounter.used - amount)
            )
            s.add(UsageEvent(org_id=org_id, metric=metric, period=period, delta=-amount,
                             reason="refund", ref_id=ref_id))

    async def usage(self, org_id: str) -> UsageSummary:
        period = current_period()
        async with self._db.session() as s:
            org = await s.get(Org, org_id)
            if org is None:
                raise NotFound("organization not found")
            plan = PLANS[org.plan_id]
            rows = await s.scalars(
                select(UsageCounter).where(UsageCounter.org_id == org_id, UsageCounter.period == period)
            )
            used = {r.metric: r.used for r in rows}
        metrics = {
            m: MetricUsage(m, used.get(m, 0), plan_limit(plan, m)) for m in (METRIC_REVIEWS, METRIC_FOLLOWUPS)
        }
        return UsageSummary(plan=plan, period=period, resets_at=period_reset(period), metrics=metrics)

    # ------------------------------------------------------------------ checkout

    async def start_checkout(self, org_id: str, actor_user_id: str, email: str, plan_id: str) -> str:
        if plan_id not in PAID_PLANS:
            raise BadRequest("choose a paid plan: pro or team")
        session = await self.provider.create_checkout_session(
            org_id=org_id, plan_id=plan_id, customer_email=email,
            success_url=f"{self._web}/billing?checkout=success",
            cancel_url=f"{self._web}/billing?checkout=cancelled",
        )
        async with self._db.session() as s, s.begin():
            audit.record(s, "billing.checkout_started", org_id=org_id, actor_user_id=actor_user_id,
                         target_type="checkout_session", target_id=session.id, details={"plan": plan_id})
        return session.url

    # ------------------------------------------------------------------ webhooks

    async def handle_webhook(self, payload: bytes, signature: str | None) -> str:
        """Verify, deduplicate and apply one webhook event. Returns the outcome label.

        Signature errors propagate as ``WebhookSignatureError`` (mapped to HTTP 400).
        """
        event = self.provider.parse_webhook(payload, signature)
        try:
            async with self._db.session() as s, s.begin():
                rec = BillingEventRecord(provider=self.provider.name, provider_event_id=event.id,
                                         type=event.type, payload=event.data)
                s.add(rec)
                await s.flush()  # unique(provider_event_id): a redelivery fails here
                outcome, org_id, replaced_subscription = await self._apply(s, event)
                rec.org_id = org_id
        except IntegrityError:
            WEBHOOK_EVENTS.labels("duplicate").inc()
            return "duplicate"
        if replaced_subscription:
            await self._cancel_replaced(org_id, replaced_subscription)
        WEBHOOK_EVENTS.labels(outcome).inc()
        return outcome

    async def _cancel_replaced(self, org_id: str | None, subscription_id: str) -> None:
        """Stop charging for the subscription a new checkout replaced.

        Runs after the commit, so the provider's "deleted" webhook for the old subscription
        already sees the new subscription id and leaves the plan alone. The event is recorded
        by now and will not be redelivered, so a failure is audited for manual follow-up.
        """
        action = "billing.subscription_replaced"
        try:
            await self.provider.cancel_subscription(subscription_id)
        except Exception:
            log.exception("cancel_replaced_subscription_failed", org_id=org_id, subscription_id=subscription_id)
            action = "billing.cancel_failed"
        async with self._db.session() as s, s.begin():
            audit.record(s, action, org_id=org_id, actor_user_id=None,
                         target_type="subscription", target_id=subscription_id)

    async def _apply(self, s: AsyncSession, event: BillingEvent) -> tuple[str, str | None, str | None]:
        """Return (outcome, org id, id of a subscription this event replaced)."""
        data = event.data
        metadata = data.get("metadata") or {}
        if event.type == "checkout.session.completed":
            org_id = data.get("client_reference_id") or metadata.get("org_id")
            plan_id = metadata.get("plan_id")
            org = await s.get(Org, org_id) if org_id else None
            if org is None or plan_id not in PAID_PLANS:
                return "ignored", org_id, None
            old = org.plan_id
            old_subscription = org.billing_subscription_id
            org.plan_id = plan_id
            org.billing_customer_id = data.get("customer") or org.billing_customer_id
            org.billing_subscription_id = data.get("subscription") or org.billing_subscription_id
            audit.record(s, "billing.plan_changed", org_id=org.id, actor_user_id=None,
                         target_type="org", target_id=org.id,
                         details={"from": old, "to": plan_id, "event": event.id})
            replaced = old_subscription if old_subscription != org.billing_subscription_id else None
            return "processed", org.id, replaced

        if event.type in ("customer.subscription.updated", "customer.subscription.deleted"):
            org = await self._org_for_subscription(s, data)
            if org is None:
                return "ignored", None, None
            subscription_id = data.get("id")
            if subscription_id and org.billing_subscription_id and subscription_id != org.billing_subscription_id:
                return "ignored", org.id, None  # an older subscription must not change the current plan
            status = data.get("status", "")
            if event.type == "customer.subscription.deleted" or status in ENDED_SUB_STATUSES:
                new_plan = "free"
            elif status in ACTIVE_SUB_STATUSES and metadata.get("plan_id") in PAID_PLANS:
                new_plan = metadata["plan_id"]
            else:
                return "ignored", org.id, None  # e.g. past_due: keep the plan while the provider retries
            if new_plan != org.plan_id:
                audit.record(s, "billing.plan_changed", org_id=org.id, actor_user_id=None,
                             target_type="org", target_id=org.id,
                             details={"from": org.plan_id, "to": new_plan, "event": event.id})
                org.plan_id = new_plan
            return "processed", org.id, None

        return "ignored", None, None

    @staticmethod
    async def _org_for_subscription(s: AsyncSession, data: dict[str, Any]) -> Org | None:
        org_id = (data.get("metadata") or {}).get("org_id")
        if org_id:
            org = await s.get(Org, org_id)
            if org is not None:
                return org
        customer = data.get("customer")
        if not customer:
            return None
        return await s.scalar(select(Org).where(Org.billing_customer_id == customer))
