"""Fake billing provider for demo mode and tests. Never talks to the network.

Webhooks are signed and verified with the same scheme Stripe documents
(``Stripe-Signature: t=<unix>,v1=<hex hmac_sha256(secret, f"{t}.{payload}")>``, 5-minute
tolerance), so the webhook endpoint, the idempotency logic and the plan changes run
through exactly the code path used in production. ``tests/test_billing.py`` checks that
signatures produced here verify with the official ``stripe`` library.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from app.ports import BillingEvent, CheckoutSession, WebhookSignatureError

TOLERANCE_S = 300


def sign_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    t = int(time.time()) if timestamp is None else timestamp
    mac = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def verify_signature(payload: bytes, header: str | None, secret: str, now: float | None = None) -> None:
    if not header:
        raise WebhookSignatureError("missing signature header")
    parts: dict[str, list[str]] = {}
    for item in header.split(","):
        k, _, v = item.strip().partition("=")
        parts.setdefault(k, []).append(v)
    try:
        t = int(parts["t"][0])
    except (KeyError, ValueError):
        raise WebhookSignatureError("malformed signature header") from None
    if abs((time.time() if now is None else now) - t) > TOLERANCE_S:
        raise WebhookSignatureError("signature timestamp outside tolerance")
    expected = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, sig) for sig in parts.get("v1", [])):
        raise WebhookSignatureError("signature mismatch")


class FakeBillingProvider:
    name = "fake"

    def __init__(self, webhook_secret: str, public_web_url: str) -> None:
        self._secret = webhook_secret
        self._web = public_web_url.rstrip("/")
        # Pending demo checkouts (session id -> details). Per-process; demo only.
        self.sessions: dict[str, dict[str, str]] = {}
        self.cancelled: list[str] = []

    async def create_checkout_session(
        self, *, org_id: str, plan_id: str, customer_email: str, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        sid = "cs_fake_" + secrets.token_hex(12)
        self.sessions[sid] = {"org_id": org_id, "plan_id": plan_id, "email": customer_email,
                              "success_url": success_url}
        return CheckoutSession(id=sid, url=f"{self._web}/billing/fake-checkout?session_id={sid}&plan={plan_id}")

    async def cancel_subscription(self, subscription_id: str) -> None:
        self.cancelled.append(subscription_id)

    def parse_webhook(self, payload: bytes, signature_header: str | None) -> BillingEvent:
        verify_signature(payload, signature_header, self._secret)
        try:
            data: dict[str, Any] = json.loads(payload)
            return BillingEvent(id=str(data["id"]), type=str(data["type"]), data=data["data"]["object"])
        except (ValueError, KeyError, TypeError):
            raise WebhookSignatureError("malformed event payload") from None

    def build_completed_event(self, session_id: str) -> tuple[bytes, str]:
        """Simulate Stripe calling our webhook after a successful test checkout."""
        s = self.sessions.pop(session_id, None)
        if s is None:
            raise KeyError(session_id)
        event = {
            "id": "evt_fake_" + secrets.token_hex(12),
            "type": "checkout.session.completed",
            "data": {"object": {
                "id": session_id,
                "object": "checkout.session",
                "client_reference_id": s["org_id"],
                "customer": "cus_fake_" + hashlib.sha256(s["org_id"].encode()).hexdigest()[:14],
                "subscription": "sub_fake_" + secrets.token_hex(8),
                "metadata": {"org_id": s["org_id"], "plan_id": s["plan_id"]},
            }},
        }
        payload = json.dumps(event, separators=(",", ":")).encode()
        return payload, sign_payload(payload, self._secret)
