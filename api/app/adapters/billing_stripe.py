"""Stripe billing adapter (test mode). Not used in tests or demo mode.

* Checkout: ``StripeClient.v1.checkout.sessions.create_async`` in ``subscription`` mode, with
  ``client_reference_id`` and metadata carrying our org and plan ids, so the webhook can
  be mapped back without trusting anything the browser sends.
* Webhooks: ``stripe.Webhook.construct_event`` verifies the ``Stripe-Signature`` header
  (HMAC-SHA256, 5-minute tolerance) against ``CRS_STRIPE_WEBHOOK_SECRET``.

The API key is read by the stripe library from ``STRIPE_API_KEY`` (use a ``sk_test_`` key);
it is never logged and never sent to the browser.
"""

from __future__ import annotations

import os
from typing import Any

from app.ports import BillingEvent, CheckoutSession, WebhookSignatureError


class StripeBillingProvider:
    name = "stripe"

    def __init__(self, webhook_secret: str, price_ids: dict[str, str]) -> None:
        import stripe  # optional dependency: pip install -e ".[stripe]"

        self._stripe = stripe
        api_key = os.environ.get("STRIPE_API_KEY", "")
        if api_key.startswith("sk_live_"):
            raise RuntimeError("refusing to start with a live Stripe key; this project uses test mode")
        self._client = stripe.StripeClient(api_key)
        self._secret = webhook_secret
        self._prices = price_ids

    async def create_checkout_session(
        self, *, org_id: str, plan_id: str, customer_email: str, success_url: str, cancel_url: str
    ) -> CheckoutSession:
        price = self._prices.get(plan_id)
        if not price:
            raise ValueError(f"no Stripe price configured for plan {plan_id!r}")
        metadata = {"org_id": org_id, "plan_id": plan_id}
        session = await self._client.v1.checkout.sessions.create_async(
            params={
                "mode": "subscription",
                "line_items": [{"price": price, "quantity": 1}],
                "success_url": success_url,
                "cancel_url": cancel_url,
                "client_reference_id": org_id,
                "customer_email": customer_email,
                "metadata": metadata,
                "subscription_data": {"metadata": metadata},
            }
        )
        return CheckoutSession(id=session.id, url=session.url or "")

    async def cancel_subscription(self, subscription_id: str) -> None:
        try:
            await self._client.v1.subscriptions.cancel_async(subscription_id)
        except self._stripe.InvalidRequestError as exc:
            if exc.code != "resource_missing":  # already cancelled: nothing left to charge
                raise

    def parse_webhook(self, payload: bytes, signature_header: str | None) -> BillingEvent:
        try:
            event: Any = self._stripe.Webhook.construct_event(payload, signature_header, self._secret)
        except (ValueError, self._stripe.SignatureVerificationError) as exc:
            raise WebhookSignatureError(str(exc)) from None
        obj = event["data"]["object"]
        data = obj.to_dict() if hasattr(obj, "to_dict") else dict(obj)
        return BillingEvent(id=event["id"], type=event["type"], data=data)
