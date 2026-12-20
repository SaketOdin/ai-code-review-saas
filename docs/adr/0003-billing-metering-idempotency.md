# ADR 0003: Billing behind a port, metered usage, idempotent webhooks

- Status: accepted
- Date: 2026-12-18

## Context

Plans (Free, Pro, Team) set monthly review and follow-up limits, a request rate, a maximum diff size and seats. Upgrades go through Stripe Checkout. Payment providers deliver webhooks at least once and possibly out of order. Tests and demo mode must never call Stripe.

## Decision

- **Port**: `BillingProvider` has `create_checkout(org, plan)` and `parse_webhook(payload, signature)`. `StripeBillingProvider` uses the official SDK (`checkout.sessions.create_async` in subscription mode, `Webhook.construct_event` for verification) and refuses `sk_live_` keys. `FakeBillingProvider` signs and verifies events with the same `t=...,v1=...` HMAC scheme and 300-second tolerance, so the demo exercises the same webhook path. A test checks that the official Stripe library accepts signatures produced by the fake signer.
- **Metering**: `usage_counters` holds one row per (org, metric, period) with the running count; `usage_events` is an append-only ledger of reservations and refunds for audit and reconciliation.
- **Idempotency**: `billing_events.provider_event_id` is unique. The handler inserts the event row and flushes in the same transaction that applies its effect. A duplicate delivery hits the unique constraint and returns `duplicate` without side effects. Concurrent deliveries race on the constraint, and exactly one wins.
- **State changes**: `checkout.session.completed` sets the org's plan from verified metadata. Subscription `updated`/`deleted` move between plans: active or trialing take the plan from metadata, ended statuses return to Free, `past_due` is left unchanged. Unknown event types are recorded and ignored.
- **Audit**: checkout starts and plan changes write audit events.

## Consequences

- Retries and replays are safe; the database is the source of truth for "already processed".
- Out-of-order delivery is tolerated for the handled events because each carries the target state rather than a delta.
- Proration, invoices, dunning and the customer portal are out of scope.
