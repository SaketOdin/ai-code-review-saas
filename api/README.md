# ai-code-review-api

FastAPI backend for the AI code review SaaS: API gateway (auth, CSRF, routing, rate limits),
business logic API (projects, reviews, findings), AI agent service (Claude or a fake reviewer)
and billing service (plans, metering, quotas, Stripe test-mode or a fake provider).

See the [repository README](../README.md) and [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).

```bash
pip install -e ".[dev]"
uvicorn app.main:app --reload       # demo mode: SQLite, fake LLM, fake billing, no keys
ruff check . && mypy app && pytest -q
python -m evals.run                 # offline eval with the fake reviewer
```
