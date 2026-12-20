# Interview guide

Notes for walking an interviewer through this project. Each section has a one-line pitch, the places in the code to show, and likely follow-up questions with honest answers.

## 60-second pitch

"It's a code-review SaaS: paste a diff or a GitHub PR and an AI agent streams severity-ranked findings tied to file and line. The LLM call is the small part. Most of the work is what makes it a product: first-party auth with rotating refresh tokens and CSRF protection, multi-tenant isolation, a quota that can't be overshot under concurrency, idempotent Stripe webhooks, SSE streaming through a Next.js proxy, Prometheus metrics, and an offline eval that runs in CI without an API key."

## Demo script (5 minutes, demo mode, no keys)

1. Sign up. Show the httpOnly cookies and the readable `crs_csrf` cookie in devtools.
2. New review, "Insert sample diff", run. Point out tokens, tool calls and findings arriving live; click a finding location to jump into the diff.
3. Ask a follow-up on a finding (a streamed POST).
4. Dashboard: usage meter moved by one review and one follow-up.
5. Billing: upgrade to Pro through the demo checkout. Explain that confirming sends a signed `checkout.session.completed` through the real webhook handler.
6. Team page: audit log shows signup, review, checkout and plan change.
7. Terminal: `pytest -q`, then `python -m evals.run`.

## Where to point in the code

| Topic | File |
|---|---|
| Agent loop, stop reasons, tool validation | `api/app/adapters/llm_claude.py`, `api/app/agent/tools.py` |
| Atomic quota | `api/app/services/billing.py` (`reserve`, `refund`), `api/tests/test_quota.py` |
| Webhook idempotency | `api/app/services/billing.py` (`handle_webhook`), `api/tests/test_billing.py` |
| Auth, refresh rotation, reuse detection | `api/app/services/auth.py`, `api/app/gateway/security.py`, `api/tests/test_auth.py` |
| Tenant isolation | `api/app/services/workspace.py` (`resolve_context`), `api/tests/test_isolation.py` |
| Streaming | `api/app/services/hub.py`, `api/app/gateway/sse.py`, `web/src/lib/sse.ts`, `web/src/lib/review-state.ts` |
| Proxy | `web/src/app/api/[...path]/route.ts`, `web/src/lib/proxy.ts` |
| Eval | `api/evals/run.py`, `api/evals/cases.json` |
| Wiring | `api/app/container.py` |

## Likely questions

**Why not let the model return JSON and parse it?**
Findings come through a `report_finding` tool with a strict schema, so each finding is a validated, typed object that can be streamed to the UI the moment it is reported. Each one is also checked against the parsed diff: unknown files are rejected, and whether the line is on the new side of a hunk is stored as `line_verified` so the UI can flag it.

**What happens if the model refuses or runs out of tokens?**
`stop_reason` is checked before running tools. A refusal fails the review with the provider's explanation and refunds quota; server-side fallback (`fallbacks="default"`) gives the request a chance on a fallback model first. `max_tokens` finishes the review as truncated and the UI shows a warning. `pause_turn` continues the loop. Turns are capped.

**Why validate tool inputs if the tool is strict?**
Tools use `eager_input_streaming`, which streams inputs without server-side buffering; the SDK's tolerant parser can return an incomplete object. Each input is validated against its JSON Schema before running, and a failure goes back to the model as an `is_error` tool result.

**How do you know the quota can't be exceeded?**
It's one conditional `UPDATE ... WHERE used + n <= limit RETURNING used`. The database serializes the row update, so there is no read-modify-write window. A test fires concurrent reservations and checks the count never exceeds the limit; CI repeats it on Postgres. See ADR 0005.

**What if Stripe sends the same webhook twice, or two at once?**
The event id has a unique constraint and is inserted in the same transaction as the plan change. The second delivery hits the constraint and becomes a no-op. ADR 0003.

**Why cookies and not a token in localStorage?**
JavaScript can't read httpOnly cookies, so XSS can't steal the session. The cost is CSRF, handled with a double-submit token and an Origin check. API clients use Bearer tokens instead. ADR 0002.

**Why SSE and not WebSockets?**
The stream is one-way, SSE is plain HTTP through the proxy and ingress, and it reuses the same auth and middleware. ADR 0004.

**How does it scale?**
The API is stateless apart from in-process review runs. Rate limits are in Redis, data in Postgres. A subscriber on a different replica falls back to persisted state and polling. The next step would be moving runs to a queue with leases so a crashed replica's runs are retried. That's listed as a known limit.

**How good is the reviewer?**
I can only state what I measured. The CI eval runs the rule-based fake reviewer on 11 diffs with 12 planted bugs: recall 0.917, precision 1.000. That number tests the pipeline and scorer, not Claude. `--live` runs the same set against Claude; I haven't published live numbers.

**Why a monolith?**
One person, small traffic, and transactions that cross service boundaries (quota + review insert, webhook + plan change). Ports keep the seams clean, so the agent service could be split out behind the `ReviewerLLM` port. ADR 0001.

## What I would do next

- Queue-backed review runs with leases and a stale-run sweeper.
- GitHub App integration to post findings as PR review comments.
- Event ids and `Last-Event-ID` resume for SSE across replicas (Redis pub/sub).
- Live eval runs tracked over time, with a larger, more varied case set.
- Playwright end-to-end tests in CI.
