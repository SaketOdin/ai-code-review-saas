"""Billing: signed webhooks, idempotent processing, plan changes, demo checkout."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest
import stripe
from sqlalchemy import func, select

from app.adapters.billing_fake import sign_payload, verify_signature
from app.config import Settings
from app.container import Container
from app.db.models import AuditEvent, BillingEventRecord, Org
from app.ports import WebhookSignatureError
from tests.conftest import make_client, signup


def _event(org_id: str, event_id: str = "evt_1", type_: str = "checkout.session.completed",
           obj: dict[str, Any] | None = None) -> bytes:
    data = obj or {"client_reference_id": org_id, "customer": "cus_123", "subscription": "sub_123",
                   "metadata": {"org_id": org_id, "plan_id": "pro"}}
    return json.dumps({"id": event_id, "type": type_, "data": {"object": data}}).encode()


async def _org(client: httpx.AsyncClient) -> str:
    return str((await client.get("/api/v1/me")).json()["active_org_id"])


async def _post_webhook(client: httpx.AsyncClient, payload: bytes, secret: str, **kw: Any) -> httpx.Response:
    return await client.post("/api/v1/billing/webhook", content=payload,
                             headers={"Stripe-Signature": sign_payload(payload, secret, **kw),
                                      "Content-Type": "application/json"})


async def test_signed_webhook_upgrades_plan(client: httpx.AsyncClient, settings: Settings) -> None:
    await signup(client)
    org = await _org(client)
    r = await _post_webhook(client, _event(org), settings.stripe_webhook_secret)
    assert r.status_code == 200 and r.json() == {"status": "processed"}
    usage = (await client.get("/api/v1/usage")).json()
    assert usage["plan"]["id"] == "pro"


async def test_webhook_rejects_bad_signatures(client: httpx.AsyncClient, settings: Settings) -> None:
    await signup(client)
    org = await _org(client)
    payload = _event(org)
    no_sig = await client.post("/api/v1/billing/webhook", content=payload)
    assert no_sig.status_code == 400
    wrong = await _post_webhook(client, payload, "whsec_wrong")
    assert wrong.status_code == 400 and wrong.json()["error"]["code"] == "invalid_signature"
    stale = await _post_webhook(client, payload, settings.stripe_webhook_secret, timestamp=int(time.time()) - 3600)
    assert stale.status_code == 400
    tampered = payload.replace(b'"pro"', b'"team"')
    sig = sign_payload(payload, settings.stripe_webhook_secret)
    t = await client.post("/api/v1/billing/webhook", content=tampered, headers={"Stripe-Signature": sig})
    assert t.status_code == 400
    assert (await client.get("/api/v1/usage")).json()["plan"]["id"] == "free"


async def test_webhook_redelivery_is_idempotent(client: httpx.AsyncClient, settings: Settings,
                                                container: Container) -> None:
    await signup(client)
    org = await _org(client)
    payload = _event(org, "evt_dup")
    first = await _post_webhook(client, payload, settings.stripe_webhook_secret)
    second = await _post_webhook(client, payload, settings.stripe_webhook_secret)
    assert first.json()["status"] == "processed"
    assert second.status_code == 200 and second.json()["status"] == "duplicate"
    async with container.db.session() as s:
        n_events = await s.scalar(select(func.count()).select_from(BillingEventRecord))
        n_audit = await s.scalar(select(func.count()).select_from(AuditEvent)
                                 .where(AuditEvent.action == "billing.plan_changed"))
    assert n_events == 1 and n_audit == 1


async def test_concurrent_duplicate_deliveries_apply_once(container: Container, settings: Settings,
                                                          client: httpx.AsyncClient) -> None:
    await signup(client)
    org = await _org(client)
    payload = _event(org, "evt_race")
    sig = sign_payload(payload, settings.stripe_webhook_secret)
    outcomes = await asyncio.gather(*[container.billing.handle_webhook(payload, sig) for _ in range(10)])
    assert sorted(outcomes) == ["duplicate"] * 9 + ["processed"]
    async with container.db.session() as s:
        n_audit = await s.scalar(select(func.count()).select_from(AuditEvent)
                                 .where(AuditEvent.action == "billing.plan_changed"))
    assert n_audit == 1


async def test_subscription_lifecycle(client: httpx.AsyncClient, settings: Settings, container: Container) -> None:
    await signup(client)
    org = await _org(client)
    secret = settings.stripe_webhook_secret
    await _post_webhook(client, _event(org, "evt_a"), secret)
    team = {"customer": "cus_123", "status": "active", "metadata": {"plan_id": "team"}}
    r = await _post_webhook(client, _event(org, "evt_b", "customer.subscription.updated", team), secret)
    assert r.json()["status"] == "processed"
    past_due = {"customer": "cus_123", "status": "past_due", "metadata": {"plan_id": "team"}}
    await _post_webhook(client, _event(org, "evt_c", "customer.subscription.updated", past_due), secret)
    async with container.db.session() as s:
        assert (await s.get(Org, org)).plan_id == "team"  # type: ignore[union-attr]
    deleted = {"customer": "cus_123", "status": "canceled", "metadata": {}}
    await _post_webhook(client, _event(org, "evt_d", "customer.subscription.deleted", deleted), secret)
    async with container.db.session() as s:
        assert (await s.get(Org, org)).plan_id == "free"  # type: ignore[union-attr]
    unknown = await _post_webhook(client, _event(org, "evt_e", "invoice.paid", {"x": 1}), secret)
    assert unknown.json()["status"] == "ignored"


async def test_demo_checkout_flow_end_to_end(client: httpx.AsyncClient) -> None:
    await signup(client)
    r = await client.post("/api/v1/billing/checkout", json={"plan": "pro"})
    assert r.status_code == 200
    url = r.json()["url"]
    assert url.startswith("http://localhost:3000/billing/fake-checkout?session_id=cs_fake_")
    session_id = httpx.URL(url).params["session_id"]
    done = await client.post("/api/v1/billing/fake/complete", json={"session_id": session_id})
    assert done.status_code == 200 and done.json()["status"] == "processed"
    assert (await client.get("/api/v1/usage")).json()["plan"]["id"] == "pro"
    again = await client.post("/api/v1/billing/fake/complete", json={"session_id": session_id})
    assert again.status_code == 404
    actions = [a["action"] for a in (await client.get("/api/v1/org/audit")).json()]
    assert "billing.checkout_started" in actions and "billing.plan_changed" in actions


async def test_checkout_session_cannot_be_completed_by_another_org(app: Any) -> None:
    async with make_client(app) as a, make_client(app) as b:
        await signup(a, "alice@example.com")
        await signup(b, "bob@example.com")
        url = (await a.post("/api/v1/billing/checkout", json={"plan": "team"})).json()["url"]
        sid = httpx.URL(url).params["session_id"]
        r = await b.post("/api/v1/billing/fake/complete", json={"session_id": sid})
        assert r.status_code == 403


async def test_plans_are_public(client: httpx.AsyncClient) -> None:
    plans = (await client.get("/api/v1/billing/plans")).json()
    assert [p["id"] for p in plans] == ["free", "pro", "team"]


def test_fake_signatures_verify_with_official_stripe_library() -> None:
    """Our demo signer uses Stripe's documented scheme; the real verifier accepts it offline."""
    payload = json.dumps({"id": "evt_x", "object": "event", "type": "checkout.session.completed",
                          "data": {"object": {"id": "cs_x"}}})
    header = sign_payload(payload.encode(), "whsec_test_secret")
    event = stripe.Webhook.construct_event(payload, header, "whsec_test_secret")
    assert event["id"] == "evt_x"
    header2 = stripe.WebhookSignature.generate_signature_header(payload, "whsec_test_secret")
    verify_signature(payload.encode(), header2, "whsec_test_secret")
    with pytest.raises(WebhookSignatureError):
        verify_signature(payload.encode(), header2, "whsec_other")


async def test_old_subscription_cannot_downgrade_after_upgrade(client: httpx.AsyncClient, settings: Settings,
                                                               container: Container) -> None:
    await signup(client)
    org = await _org(client)
    secret = settings.stripe_webhook_secret

    def checkout(sub: str, plan: str) -> dict[str, Any]:
        return {"client_reference_id": org, "customer": "cus_123", "subscription": sub,
                "metadata": {"org_id": org, "plan_id": plan}}

    async def plan() -> str:
        async with container.db.session() as s:
            return (await s.get(Org, org)).plan_id  # type: ignore[union-attr]

    await _post_webhook(client, _event(org, "evt_1", obj=checkout("sub_pro", "pro")), secret)
    assert container.billing_provider.cancelled == []  # type: ignore[attr-defined]
    await _post_webhook(client, _event(org, "evt_2", obj=checkout("sub_team", "team")), secret)
    assert container.billing_provider.cancelled == ["sub_pro"]  # type: ignore[attr-defined]

    gone = {"id": "sub_pro", "customer": "cus_123", "status": "canceled", "metadata": {"org_id": org}}
    r = await _post_webhook(client, _event(org, "evt_3", "customer.subscription.deleted", gone), secret)
    assert r.json()["status"] == "ignored" and await plan() == "team"
    current = {**gone, "id": "sub_team"}
    await _post_webhook(client, _event(org, "evt_4", "customer.subscription.deleted", current), secret)
    assert await plan() == "free"


async def test_failed_cancellation_is_audited_and_keeps_the_new_plan(
        client: httpx.AsyncClient, settings: Settings, container: Container,
        monkeypatch: pytest.MonkeyPatch) -> None:
    await signup(client)
    org = await _org(client)

    async def boom(_: str) -> None:
        raise RuntimeError("provider down")

    monkeypatch.setattr(container.billing_provider, "cancel_subscription", boom)
    await _post_webhook(client, _event(org, "evt_1"), settings.stripe_webhook_secret)
    team = {"client_reference_id": org, "customer": "cus_123", "subscription": "sub_new",
            "metadata": {"org_id": org, "plan_id": "team"}}
    r = await _post_webhook(client, _event(org, "evt_2", obj=team), settings.stripe_webhook_secret)
    assert r.json()["status"] == "processed"
    assert (await client.get("/api/v1/usage")).json()["plan"]["id"] == "team"
    assert "billing.cancel_failed" in [a["action"] for a in (await client.get("/api/v1/org/audit")).json()]
