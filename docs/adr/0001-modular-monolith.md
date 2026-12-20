# ADR 0001: Modular monolith instead of microservices

- Status: accepted
- Date: 2026-12-18

## Context

The product has four logical parts: an API gateway (auth, routing, rate limits), business logic (projects, reviews, findings), an AI agent service (LLM calls and tools) and billing (plans, metering, webhooks). They could be deployed as separate services.

The team is one person, the traffic is small, and the parts share one database and several transactions. Reserving quota and inserting a review, or recording a webhook and changing a plan, must commit or fail together.

## Decision

Build one deployable FastAPI process with hard internal boundaries:

- Services talk to infrastructure only through ports (`app/ports.py`), wired in a single `app/container.py`.
- The gateway layer (`app/gateway/`) owns HTTP concerns; services never see `Request` objects.
- Each service owns its tables; cross-service calls go through service methods, not shared queries.

## Consequences

- One transaction can span quota reservation and the review insert, so there is no distributed-transaction or saga machinery.
- Local development and tests run in one process with SQLite and in-memory adapters.
- The AI agent service is the most likely candidate to split out (its latency and scaling profile differ). The `ReviewerLLM` port is the seam: a remote adapter could call a separate agent service without changing `ReviewService`.
- Scaling is per process rather than per service. Long-running reviews share the API's worker pool; see the known limits in ARCHITECTURE.md.
