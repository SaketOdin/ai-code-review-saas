# ADR 0005: Atomic quota reservation with refunds

- Status: accepted
- Date: 2026-12-18

## Context

Each plan allows a number of reviews and follow-ups per month. A naive "read count, compare, write count + 1" lets concurrent requests overshoot the limit. Reviews can also fail after they are accepted (provider error, refusal), and users should not pay quota for those.

## Decision

- Reserve before doing work, with a single conditional statement:

  ```sql
  UPDATE usage_counters
     SET used = used + :n
   WHERE org_id = :org AND metric = :metric AND period = :period
     AND used + :n <= :limit
  RETURNING used
  ```

  No row returned means the quota is exhausted (HTTP 402 `quota_exceeded`). The counter row for the period is created first with a dialect-specific insert-on-conflict-do-nothing, so concurrent first requests do not collide.
- The database enforces the invariant; there is no application lock, so it holds across replicas.
- Refund (decrement, floored at zero) when a reserved unit is not used: the review insert fails, the run fails, or a follow-up stream ends without completing. Reservations and refunds are written to the `usage_events` ledger.
- Request rate limits are separate: a per-user, per-plan token bucket (atomic Lua script in Redis, in-memory fallback).

## Verification

- `tests/test_quota.py` fires concurrent reservations at SQLite and asserts the counter never exceeds the limit and the number of successes equals the limit.
- `tests/test_integration.py` runs the same race against Postgres when `CRS_TEST_DATABASE_URL` is set (CI does this).

## Consequences

- Correct under concurrency without locks or serializable isolation.
- The counter can briefly include in-flight work that is later refunded; the UI shows the counter as-is.
