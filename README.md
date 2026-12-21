# AI Code Review SaaS

A full-stack GenAI SaaS: sign up, paste a diff, upload a patch or give a public GitHub PR URL, and watch an AI agent stream a **severity-ranked code review** whose findings are tied to a file and line. A dashboard shows past reviews, usage against your plan's quota, and billing.

It is a portfolio project, built to show production concerns around an LLM feature: auth, multi-tenancy, atomic quotas, idempotent billing webhooks, streaming, observability and an offline eval.

```mermaid
flowchart TD
    U[Browser: Next.js app] -->|same-origin /api/v1/*| BFF[Next.js route handler proxy]
    BFF --> GW[FastAPI gateway<br/>auth, CSRF, Origin check, per-plan rate limits]
    GW --> BL[Business logic<br/>projects, reviews, findings, audit]
    GW --> AG[AI agent service<br/>Claude tool loop, structured findings, follow-ups]
    GW --> BI[Billing service<br/>plans, metering, atomic quota, Stripe webhooks]
    AG -. tools: file context, project rules, similar findings .-> BL
    BL --> DB[(Postgres / SQLite)]
    BI --> DB
    AG --> VEC[(pgvector / in-memory index)]
    GW --> RD[(Redis token bucket / in-memory)]
    GW -->|SSE: token, tool, finding, done| U
```

## What is in the box

| Area | Implementation |
|---|---|
| Web | Next.js 16 App Router + TypeScript. Landing, signup/login, dashboard, new review (paste / upload / PR URL), live review page with diff view and follow-up questions, projects with review rules, billing, team and audit log. |
| API | FastAPI, hexagonal layout (`app/ports.py`, `app/adapters/`, one `app/container.py`), pydantic-settings with the `CRS_` prefix. |
| Auth | Email + password (argon2id), 15-minute JWT access token and rotating refresh tokens in httpOnly cookies, refresh-token reuse detection, double-submit CSRF plus an Origin check, Bearer tokens for API clients. Orgs with owner/admin/member roles. |
| AI agent | Anthropic Python SDK, `claude-opus-5-5`, adaptive thinking, configurable effort, streaming, prompt-cached system prompt and tools, strict tool schemas with `eager_input_streaming` and client-side validation, server-side refusal fallback, `stop_reason` handling (refusal, max_tokens, pause_turn). |
| Billing | Free / Pro / Team plans, a usage ledger, an atomic quota reservation (single conditional `UPDATE`) with refunds on failure, Stripe test-mode Checkout behind a port, and signature-verified, idempotent webhooks. A fake provider drives the same webhook path in demo mode. |
| Data | SQLAlchemy 2 async + Alembic. Postgres in compose/CI, SQLite for dev and tests. Optional pgvector index for similar past findings (in-memory fallback). Redis for rate limits and the GitHub fetch cache (in-memory fallback). |
| Ops | Prometheus metrics at `/metrics`, structlog JSON logs with request ids, `/healthz` and `/readyz`, multi-stage non-root Dockerfiles, docker-compose, Kubernetes manifests, GitHub Actions CI. |

## Quick start (demo mode, no keys)

Demo mode uses a deterministic rule-based reviewer and fake billing, so the whole product works offline.

```bash
# API
cd api
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
uvicorn app.main:app --port 8000

# Web (second terminal)
cd web
npm install
npm run dev                                         # http://localhost:3000, proxies /api to :8000
```

Or the full stack with Postgres + pgvector + Redis: `docker compose up --build`.

To use Claude, set `CRS_LLM_PROVIDER=claude` and give the SDK a credential: `ant auth login` on your own machine, or `ANTHROPIC_API_KEY` on a server. For Stripe test mode, set `CRS_BILLING_PROVIDER=stripe`, `STRIPE_API_KEY` (a test key; live keys are refused) and the webhook secret and price ids from `.env.example`.

## Checks

```bash
cd api && ruff check . && mypy app evals tests && pytest -q
python -m evals.run --min-recall 0.8 --min-precision 0.9     # offline eval with the fake reviewer
cd web && npm run lint && npm run typecheck && npm test && npm run build
```

Integration tests for the Postgres quota race, webhook dedup on Postgres, pgvector tenant scoping and the Redis token bucket run when `CRS_TEST_DATABASE_URL` and `CRS_TEST_REDIS_URL` are set (CI sets both via service containers).

## Offline eval

`api/evals/` holds 11 hand-written diffs with 12 planted bugs (plus one clean refactor) and a scorer that matches findings to bugs by file and line (tolerance 1). In CI it runs against the **rule-based fake reviewer**, as a regression gate for the pipeline, not as a measure of model quality. Its current result is recall 0.917, precision 1.000 (11 of 12 bugs; it cannot see the race condition in case 09). `python -m evals.run --live` runs the same cases against Claude; no live results are reported here because none have been run.

## Repository layout

```
api/     FastAPI service, Alembic migrations, tests, offline eval
web/     Next.js app (BFF proxy in src/app/api/[...path]/route.ts)
deploy/  Kubernetes manifests (kustomize)
docs/    ARCHITECTURE.md, ADRs, INTERVIEW_GUIDE.md
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design and [docs/adr/](docs/adr/) for the decisions behind it.

## Run in a dev container

Needs Docker Desktop and VS Code with the **Dev Containers** extension (or the `devcontainer` CLI).
Open the repo and choose **Reopen in Container**. It installs the dependencies and starts Postgres + pgvector and Redis next to it, reachable on `localhost`, so the commands below work as-is:

```bash
cd api && pytest -q && cd ../web && npm test   # includes the integration tests against the real services
```

Ports forwarded to your machine: 3000, 8000. The same setup is built and tested in CI (`.github/workflows/devcontainer.yml`).

## License

MIT, see [LICENSE](LICENSE).

Designed and directed by Saket Gupta; code largely written with Claude (AI pair-programmer).
