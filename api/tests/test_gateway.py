"""Gateway concerns: per-plan rate limits, SSE framing/heartbeats, GitHub fetch safety, ops endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import httpx
import pytest

from app.adapters.cache import MemoryCache
from app.adapters.github import GitHubDiffFetcher, PullRequestFetchError, parse_pr_url
from app.adapters.ratelimit import MemoryTokenBucket
from app.domain import models
from app.gateway.sse import _with_heartbeat, format_sse
from tests.conftest import signup


async def test_memory_token_bucket() -> None:
    bucket = MemoryTokenBucket()
    results = [await bucket.allow("k", 3) for _ in range(4)]
    assert [ok for ok, _ in results] == [True, True, True, False]
    assert results[-1][1] > 0
    assert (await bucket.allow("other", 3))[0], "buckets are per key"


async def test_per_user_plan_rate_limit_returns_429_with_retry_after(client: httpx.AsyncClient) -> None:
    original = models.PLANS["free"]
    models.PLANS["free"] = replace(original, requests_per_minute=3)
    try:
        await signup(client)
        codes = [(await client.get("/api/v1/reviews")).status_code for _ in range(5)]
        assert codes[:3] == [200, 200, 200] and codes[3] == 429
        r = await client.get("/api/v1/reviews")
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
        assert r.json()["error"]["code"] == "rate_limited"
    finally:
        models.PLANS["free"] = original


async def test_sse_heartbeat_does_not_cancel_slow_source() -> None:
    async def slow() -> AsyncIterator[dict[str, Any]]:
        await asyncio.sleep(0.05)
        yield {"event": "token", "data": {"text": "hi"}}

    out = [chunk async for chunk in _with_heartbeat(slow(), interval=0.01)]
    assert out[0] == ": ping\n\n"
    assert out[-1] == format_sse("token", {"text": "hi"})


def test_pr_url_validation() -> None:
    assert parse_pr_url("https://github.com/octo/demo/pull/42") == ("octo", "demo", 42)
    assert parse_pr_url("https://github.com/octo/demo.js/pull/42#discussion") == ("octo", "demo.js", 42)
    for bad in ("http://github.com/o/r/pull/1", "https://github.com.evil.io/o/r/pull/1",
                "https://github.com/o/r/issues/1", "https://github.com/o/../pull/1", "file:///etc/passwd"):
        with pytest.raises(PullRequestFetchError):
            parse_pr_url(bad)


async def test_github_fetcher_caches_and_rejects_foreign_redirects() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.host == "patch-diff.githubusercontent.com":
            return httpx.Response(200, text="diff --git a/x b/x\n")
        if request.url.path.endswith("/7.diff"):
            return httpx.Response(302, headers={"location": "https://patch-diff.githubusercontent.com/raw/o/r/pull/7.diff"})
        if request.url.path.endswith("/8.diff"):
            return httpx.Response(302, headers={"location": "https://169.254.169.254/latest/meta-data"})
        return httpx.Response(404)

    f = GitHubDiffFetcher(MemoryCache(), transport=httpx.MockTransport(handler))
    assert (await f.fetch_pr_diff("o", "r", 7)).startswith("diff --git")
    await f.fetch_pr_diff("o", "r", 7)
    assert len(seen) == 2, "second fetch served from cache"
    with pytest.raises(PullRequestFetchError):
        await f.fetch_pr_diff("o", "r", 8)
    with pytest.raises(PullRequestFetchError):
        await f.fetch_pr_diff("o", "r", 9)


async def test_ops_endpoints(client: httpx.AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    ready = await client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["db"] is True
    meta = (await client.get("/api/v1/meta")).json()
    assert meta == {"demo_mode": True, "llm_provider": "fake", "model": "fake-reviewer", "billing_provider": "fake"}
    r = await client.get("/healthz", headers={"X-Request-ID": "abc"})
    assert r.headers["x-request-id"] == "abc"
