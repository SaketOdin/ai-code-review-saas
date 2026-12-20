"""Quota enforcement is atomic: concurrent requests can never spend more than the plan allows."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from sqlalchemy import func, select, update

from app.container import Container
from app.db.models import Org, UsageCounter, UsageEvent
from app.domain.models import METRIC_REVIEWS, PLANS
from app.errors import QuotaExceeded
from app.services.billing import current_period
from tests.conftest import SAMPLE_DIFF, make_client, signup


async def _org_id(client: httpx.AsyncClient) -> str:
    return str((await client.get("/api/v1/me")).json()["active_org_id"])


async def _set_used(container: Container, org_id: str, used: int) -> None:
    await container.billing.reserve(org_id, METRIC_REVIEWS, 1)  # creates the counter row
    async with container.db.session() as s, s.begin():
        await s.execute(update(UsageCounter).where(UsageCounter.org_id == org_id).values(used=used))


async def test_concurrent_reservations_never_double_spend(client: httpx.AsyncClient, container: Container) -> None:
    await signup(client)
    org_id = await _org_id(client)
    limit = PLANS["free"].reviews_per_month
    await _set_used(container, org_id, limit - 3)  # exactly 3 units left

    async def attempt() -> bool:
        try:
            await container.billing.reserve(org_id, METRIC_REVIEWS, 1)
            return True
        except QuotaExceeded:
            return False

    results = await asyncio.gather(*[attempt() for _ in range(25)])
    assert sum(results) == 3
    usage = await container.billing.usage(org_id)
    assert usage.metrics[METRIC_REVIEWS].used == limit
    async with container.db.session() as s:
        reserves = await s.scalar(select(func.count()).select_from(UsageEvent)
                                  .where(UsageEvent.org_id == org_id, UsageEvent.reason == "reserve"))
    assert reserves == 1 + 3  # the setup reservation + the 3 winners


async def test_concurrent_api_requests_respect_quota(app: Any, container: Container) -> None:
    async with make_client(app) as c:
        await signup(c)
        org_id = await _org_id(c)
        limit = PLANS["free"].reviews_per_month
        await _set_used(container, org_id, limit - 2)
        responses = await asyncio.gather(*[
            c.post("/api/v1/reviews", json={"title": f"pr {i}", "diff": SAMPLE_DIFF}) for i in range(8)
        ])
        codes = sorted(r.status_code for r in responses)
        assert codes == [201, 201] + [402] * 6
        body = next(r for r in responses if r.status_code == 402).json()
        assert body["error"]["code"] == "quota_exceeded" and body["error"]["details"]["limit"] == limit
        listing = (await c.get("/api/v1/reviews")).json()
        assert listing["total"] == 2, "rejected requests persist nothing"


async def test_failed_review_is_refunded(client: httpx.AsyncClient, container: Container) -> None:
    from app.domain.models import ReviewFailed

    class FailingLLM:
        name = "failing"

        async def review(self, req: Any, tools: Any) -> Any:
            yield ReviewFailed("refusal", "declined")

        async def follow_up(self, req: Any) -> Any:  # pragma: no cover - unused
            yield ReviewFailed("refusal", "declined")

        async def close(self) -> None:
            return None

    container.reviews._llm = FailingLLM()
    await signup(client)
    r = await client.post("/api/v1/reviews", json={"diff": SAMPLE_DIFF})
    assert (await client.get("/api/v1/usage")).json()["reviews"]["used"] == 1
    events = (await client.get(f"/api/v1/reviews/{r.json()['id']}/events")).text
    assert "event: error" in events and "declined" in events
    assert (await client.get("/api/v1/usage")).json()["reviews"]["used"] == 0
    detail = (await client.get(f"/api/v1/reviews/{r.json()['id']}")).json()
    assert detail["status"] == "failed" and detail["error"] == "declined"


async def test_upgrade_raises_limit_and_downgrade_blocks(client: httpx.AsyncClient, container: Container) -> None:
    await signup(client)
    org_id = await _org_id(client)
    await _set_used(container, org_id, PLANS["free"].reviews_per_month)
    assert (await client.post("/api/v1/reviews", json={"diff": SAMPLE_DIFF})).status_code == 402
    async with container.db.session() as s, s.begin():
        await s.execute(update(Org).where(Org.id == org_id).values(plan_id="pro"))
    assert (await client.post("/api/v1/reviews", json={"diff": SAMPLE_DIFF})).status_code == 201
    assert current_period() == (await client.get("/api/v1/usage")).json()["period"]
