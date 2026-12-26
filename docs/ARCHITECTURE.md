# Architecture

## Overview

The system is a **modular monolith** (see [ADR 0001](adr/0001-modular-monolith.md)): one FastAPI process holds the gateway layer and three services, each behind ports so infrastructure can be swapped without touching business rules. A Next.js app talks to it through a same-origin proxy.

```mermaid
flowchart LR
    subgraph Browser
        UI[Next.js pages<br/>fetch + SSE reader]
    end
    subgraph Web["web (Next.js server)"]
        P["/api/[...path] route handler<br/>allow-listed headers, streaming body"]
    end
    subgraph API["api (FastAPI)"]
        MW[Middleware<br/>request id, Origin check, metrics]
        SEC[Gateway deps<br/>JWT or Bearer, CSRF, org context, rate limit]
        R[Routers: auth, app, billing]
        S1[WorkspaceService / AuthService]
        S2[ReviewService + ReviewHub]
        S3[AI agent: ClaudeReviewer or FakeReviewer]
        S4[BillingService]
        AU[Audit log]
    end
    DB[(Postgres / SQLite)]
    RD[(Redis)]
    VX[(pgvector)]
    ST[Stripe test mode]
    GH[github.com]

    UI --> P --> MW --> SEC --> R
    R --> S1 & S2 & S4
    S2 --> S3
    S2 --> VX
    S2 --> GH
    S4 --> ST
    S1 & S2 & S4 --> DB
    S1 & S2 & S4 --> AU
    SEC --> RD
```

### Layers in `api/app`

| Layer | Path | Role |
|---|---|---|
| Domain | `domain/` | Pure types and rules: severities, plans and limits, roles, the unified-diff parser. No I/O. |
| Ports | `ports.py` | Protocols for the LLM, billing provider, rate limiter, cache, vector index and diff fetcher. |
| Adapters | `adapters/` | Claude and fake reviewers, Stripe and fake billing, Redis and memory limiters/caches, pgvector and memory indexes, GitHub fetcher. |
| Services | `services/` | Use cases: auth, workspace/projects, reviews, billing, audit, the in-process review hub. |
| Gateway | `gateway/` | HTTP: routers, schemas, cookies, CSRF, org resolution, rate limiting, SSE framing. |
| Wiring | `container.py`, `main.py` | Builds adapters from settings (one place), app factory, lifespan, error envelope, ops endpoints. |

## Request path of a review

```mermaid
sequenceDiagram
    participant B as Browser
    participant W as Next.js proxy
    participant G as Gateway
    participant R as ReviewService
    participant Q as BillingService
    participant A as Agent (LLM + tools)
    participant D as DB

    B->>W: POST /api/v1/reviews (cookie, X-CSRF-Token)
    W->>G: forward allow-listed headers + body
    G->>G: JWT, CSRF, Origin, org membership, per-plan token bucket
    G->>R: create(ctx, diff | pr_url | upload)
    R->>R: size check against plan, parse diff (422 if invalid)
    R->>Q: reserve(org, "reviews", 1)
    Q->>D: UPDATE usage SET used = used + 1 WHERE used + 1 <= limit RETURNING used
    Q-->>R: ok, or 402 quota_exceeded
    R->>D: insert review (pending) + audit event
    R-->>B: 201 {id}
    B->>G: GET /reviews/{id}/events (SSE)
    G->>R: claim pending -> running (atomic), start background run
    R->>A: review(diff, rules)
    loop agent tool loop
        A->>R: tool call (get_file_context, get_project_rules, search_similar_findings, report_finding)
        R-->>B: event: tool / finding / token
    end
    A-->>R: finished (stop_reason, usage)
    R->>D: findings, summary, tokens, status
    R-->>B: event: done
    Note over R,Q: on failure: status failed, quota refunded, audit event
```

## AI agent service

`adapters/llm_claude.py` implements the `ReviewerLLM` port with the Anthropic SDK:

- `claude-opus-5-5`, `thinking={"type": "adaptive"}`, `output_config={"effort": ...}` (default `medium`, configurable via `CRS_CLAUDE_EFFORT`).
- `client.beta.messages.stream(...)` with `betas=["server-side-fallback-2026-07-01"]` and `fallbacks="default"`, so a refusal can be retried server-side on a fallback model.
- The system prompt and the tool list carry `cache_control`, so repeated reviews reuse the cached prefix.
- Tools are `strict: true` with `eager_input_streaming: true`. Because eager streaming can deliver a partial input, each tool input is validated against its JSON Schema before it runs; invalid input returns an `is_error` tool result instead of executing.
- `stop_reason` is checked before tools run: `refusal` fails the review with the provider's explanation, `max_tokens` ends it as truncated (the UI warns), `pause_turn` continues, and the loop is capped by `CRS_CLAUDE_MAX_TURNS`.
- No sampling parameters, no prefill, no forced `tool_choice` (the model rejects forced choice); findings are reported through the `report_finding` tool and validated against the diff (the file must be in the diff, line must be >= 1; whether the line is on the new side of a hunk is stored as `line_verified`).

`adapters/llm_fake.py` is a deterministic rule-based reviewer used for demo mode, tests and the CI eval. It calls the same tools, so the service code path is identical.

## Tenancy and authorization

Every org-scoped query filters on `org_id` from `OrgContext`, which the gateway resolves from the user's memberships (an optional `X-Org-Id` header picks an org; a non-member gets 404, not 403, to avoid leaking existence). Roles are checked in services with `ctx.require(Role.admin)`. `tests/test_isolation.py` checks that a second org cannot read, stream, ask about or list another org's reviews, projects, members or audit log. The vector index search is scoped by `org_id` too (tested against pgvector in the integration suite).

## Streaming

Reviews stream over Server-Sent Events (see [ADR 0004](adr/0004-sse-streaming.md)). A run is a background task owned by an in-process `ReviewHub`. A subscriber gets the run's event history replayed and then live events. If the run lives in another replica, the endpoint falls back to a snapshot of persisted findings plus polling of the review row until it reaches a terminal state. A `: ping` comment is sent every 15 s to keep proxies from closing idle connections.

The browser reads SSE with `fetch` and a stream reader (`web/src/lib/sse.ts`) rather than `EventSource`, so follow-up questions can be POSTs carrying the CSRF header, and navigation aborts the request.

## Billing and quota

See [ADR 0003](adr/0003-billing-metering-idempotency.md) and [ADR 0005](adr/0005-quota-atomicity.md). In short: quota is reserved before work starts, with one conditional `UPDATE`, and refunded if the work fails; webhooks are verified, recorded by unique provider event id, and applied in the same transaction, so a retried webhook is a no-op.

## Observability

- `structlog` logs with a request id (`X-Request-ID` is accepted or generated, and echoed back).
- Prometheus metrics, all prefixed `crs_`: HTTP requests and latency, reviews by outcome, review duration, findings by severity, LLM tokens, tool calls, quota rejections, rate-limited requests, webhook events by outcome.
- `/healthz` (process up) and `/readyz` (database reachable).

## Configuration

All backend settings are `CRS_*` environment variables (`api/app/config.py`). With nothing set the app runs in demo mode on SQLite. `CRS_ENV=prod` refuses to start with the dev JWT secret, a short secret, insecure cookies, or the dev webhook secret when Stripe is enabled.

## Known limits

- Background review tasks are in-process. A replica that dies mid-review leaves the review `running`. Such reviews are failed and refunded after 90 minutes, at the next startup or when someone opens them, but they are not retried; a production version would hand runs to a queue (for example Redis streams or a job table with leases).
- The GitHub fetcher only reads public PRs through the `.diff` endpoint; there is no GitHub App integration.
- The display diff parser in the web app is for rendering only; the backend parser is authoritative for line verification.
