"""Shared fixtures. Every test gets a fresh SQLite file database and in-memory adapters;
no test touches the network, Redis, Postgres, Stripe or the Claude API."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.container import Container, build_container
from app.main import create_app

SAMPLE_DIFF = """\
diff --git a/app/db.py b/app/db.py
index 1111111..2222222 100644
--- a/app/db.py
+++ b/app/db.py
@@ -1,4 +1,9 @@
 import sqlite3

-def get_user(conn, user_id):
-    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
+API_KEY = "demo-not-a-real-key-123"
+
+def get_user(conn, user_id):
+    return conn.execute(f"SELECT * FROM users WHERE id = {user_id}").fetchone()
+
+def all_users(conn, cache={}):
+    return conn.execute("SELECT * FROM users").fetchall()
"""

CLEAN_DIFF = """\
diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1,2 +1,3 @@
 # Project
 Some text.
+More documentation.
"""


class FakeDiffFetcher:
    def __init__(self, diffs: dict[str, str] | None = None) -> None:
        self.diffs = diffs or {}
        self.calls: list[tuple[str, str, int]] = []

    async def fetch_pr_diff(self, owner: str, repo: str, number: int) -> str:
        self.calls.append((owner, repo, number))
        from app.adapters.github import PullRequestFetchError

        key = f"{owner}/{repo}#{number}"
        if key not in self.diffs:
            raise PullRequestFetchError("pull request not found (only public repositories are supported)")
        return self.diffs[key]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}",
        fake_llm_delay_ms=0,
        login_attempts_per_minute=1000,
        public_web_url="http://localhost:3000",
    )


@pytest.fixture
def fetcher() -> FakeDiffFetcher:
    return FakeDiffFetcher({"octo/demo#7": SAMPLE_DIFF})


@pytest.fixture
async def container(settings: Settings, fetcher: FakeDiffFetcher) -> AsyncIterator[Container]:
    c = build_container(settings, fetcher=fetcher)
    await c.start()
    yield c
    await c.reviews.hub.wait_idle()
    await c.close()


@pytest.fixture
def app(settings: Settings, container: Container) -> Any:
    application = create_app(settings, container)
    application.state.container = container  # ASGITransport does not run the lifespan
    return application


def make_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@pytest.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(app) as c:
        yield c


async def signup(client: httpx.AsyncClient, email: str = "alice@example.com",
                 password: str = "correct horse battery", org_name: str | None = None) -> dict[str, Any]:
    r = await client.post("/api/v1/auth/signup", json={"email": email, "password": password, "org_name": org_name})
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    client.headers["X-CSRF-Token"] = body["csrf_token"]
    return body


def parse_sse(text: str) -> list[tuple[str, Any]]:
    events: list[tuple[str, Any]] = []
    for block in text.split("\n\n"):
        name, data = None, None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if name is not None:
            events.append((name, data))
    return events


async def run_review(client: httpx.AsyncClient, diff: str = SAMPLE_DIFF, **extra: Any) -> tuple[str, list[tuple[str, Any]]]:
    r = await client.post("/api/v1/reviews", json={"title": "Test PR", "diff": diff, **extra})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    ev = await client.get(f"/api/v1/reviews/{rid}/events")
    assert ev.status_code == 200, ev.text
    assert ev.headers["content-type"].startswith("text/event-stream")
    return rid, parse_sse(ev.text)
