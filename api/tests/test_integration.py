"""Integration tests against real Postgres (+pgvector) and Redis.

Skipped unless ``CRS_TEST_DATABASE_URL`` (``postgresql+asyncpg://...``) and/or
``CRS_TEST_REDIS_URL`` are set. CI sets both, using service containers.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.adapters.ratelimit import RedisTokenBucket
from app.adapters.vectors import HashingEmbedder, PgVectorIndex
from app.config import Settings
from app.container import Container, build_container
from app.domain.models import METRIC_REVIEWS, PLANS
from app.errors import QuotaExceeded

PG_URL = os.environ.get("CRS_TEST_DATABASE_URL")
REDIS_URL = os.environ.get("CRS_TEST_REDIS_URL")
API_DIR = Path(__file__).resolve().parents[1]

needs_pg = pytest.mark.skipif(not PG_URL, reason="CRS_TEST_DATABASE_URL not set")
needs_redis = pytest.mark.skipif(not REDIS_URL, reason="CRS_TEST_REDIS_URL not set")


@pytest.fixture(scope="module")
def migrated() -> None:
    if not PG_URL:
        pytest.skip("CRS_TEST_DATABASE_URL not set")
    proc = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=API_DIR,
                          env={**os.environ, "CRS_DATABASE_URL": PG_URL}, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr


@pytest.fixture
async def pg(migrated: None) -> AsyncIterator[Container]:
    assert PG_URL
    c = build_container(Settings(env="test", database_url=PG_URL, auto_create_schema=False,
                                 vector_backend="pgvector", redis_url=REDIS_URL))
    await c.start()
    yield c
    await c.close()


@needs_pg
async def test_postgres_quota_race_is_atomic(pg: Container) -> None:
    user = await pg.auth.signup(f"race-{os.urandom(4).hex()}@example.com", "correct horse battery")
    ctx = await pg.workspace.resolve_context(user.id, None)
    limit = PLANS["free"].reviews_per_month

    async def attempt() -> bool:
        try:
            await pg.billing.reserve(ctx.org_id, METRIC_REVIEWS)
            return True
        except QuotaExceeded:
            return False

    results = await asyncio.gather(*[attempt() for _ in range(limit + 15)])
    assert sum(results) == limit


@needs_pg
async def test_postgres_webhook_dedup(pg: Container) -> None:
    import json

    from app.adapters.billing_fake import sign_payload

    user = await pg.auth.signup(f"hook-{os.urandom(4).hex()}@example.com", "correct horse battery")
    ctx = await pg.workspace.resolve_context(user.id, None)
    payload = json.dumps({"id": f"evt_{os.urandom(6).hex()}", "type": "checkout.session.completed",
                          "data": {"object": {"client_reference_id": ctx.org_id,
                                              "metadata": {"plan_id": "pro"}}}}).encode()
    sig = sign_payload(payload, pg.settings.stripe_webhook_secret)
    outcomes = await asyncio.gather(*[pg.billing.handle_webhook(payload, sig) for _ in range(5)])
    assert sorted(outcomes) == ["duplicate"] * 4 + ["processed"]


@needs_pg
async def test_pgvector_search_is_tenant_scoped(pg: Container) -> None:
    idx = PgVectorIndex(pg.db.engine)
    emb = HashingEmbedder()
    a = await pg.workspace.resolve_context(
        (await pg.auth.signup(f"va-{os.urandom(4).hex()}@example.com", "correct horse battery")).id, None)
    b = await pg.workspace.resolve_context(
        (await pg.auth.signup(f"vb-{os.urandom(4).hex()}@example.com", "correct horse battery")).id, None)
    v = emb.embed("sql injection via f-string")
    await idx.add(a.org_id, os.urandom(8).hex(), "rev-a", v, {"title": "SQL injection", "file": "x.py", "severity": "critical"})
    hits = await idx.search(a.org_id, v, 3)
    assert hits and hits[0].title == "SQL injection" and hits[0].score > 0.99
    assert await idx.search(b.org_id, v, 3) == []


@needs_redis
async def test_redis_token_bucket() -> None:
    from redis.asyncio import Redis

    assert REDIS_URL
    r = Redis.from_url(REDIS_URL)
    bucket = RedisTokenBucket(r)
    key = f"test:{os.urandom(4).hex()}"
    results = [(await bucket.allow(key, 2))[0] for _ in range(3)]
    await r.aclose()
    assert results == [True, True, False]
