"""End-to-end API tests of the review flow in demo mode (fake LLM, fake billing)."""

from __future__ import annotations

import httpx

from app.container import Container
from tests.conftest import CLEAN_DIFF, SAMPLE_DIFF, FakeDiffFetcher, parse_sse, run_review, signup


async def test_review_streams_findings_and_persists(client: httpx.AsyncClient) -> None:
    await signup(client)
    rid, events = await run_review(client)
    names = [n for n, _ in events]
    assert names[0] == "status" and events[0][1]["status"] == "running"
    assert "token" in names and "tool" in names
    assert names[-1] == "done"
    findings = [d for n, d in events if n == "finding"]
    titles = {f["title"] for f in findings}
    assert "SQL built from string interpolation" in titles
    assert "Hard-coded credential" in titles
    assert "Mutable default argument" in titles
    sql = next(f for f in findings if f["title"].startswith("SQL"))
    assert sql["file"] == "app/db.py" and sql["line"] == 6 and sql["severity"] == "critical"
    assert sql["line_verified"] is True

    detail = (await client.get(f"/api/v1/reviews/{rid}")).json()
    assert detail["status"] == "completed"
    assert detail["model"] == "fake-reviewer"
    assert detail["findings"] == len(findings)
    severities = [f["severity"] for f in detail["findings_list"]]
    order = ["critical", "high", "medium", "low", "info"]
    assert severities == sorted(severities, key=order.index), "findings are severity-ranked"
    assert "Summary:" in detail["summary"]


async def test_reconnect_replays_completed_review(client: httpx.AsyncClient) -> None:
    await signup(client)
    rid, first = await run_review(client)
    again = parse_sse((await client.get(f"/api/v1/reviews/{rid}/events")).text)
    assert [d["id"] for n, d in again if n == "finding"] == [d["id"] for n, d in first if n == "finding"]
    assert again[-1][0] == "done"


async def test_clean_diff_has_no_findings(client: httpx.AsyncClient) -> None:
    await signup(client)
    _, events = await run_review(client, CLEAN_DIFF)
    assert not [d for n, d in events if n == "finding"]
    assert events[-1][0] == "done"


async def test_list_and_usage_and_stats(client: httpx.AsyncClient) -> None:
    await signup(client)
    await run_review(client)
    await run_review(client, CLEAN_DIFF)
    listing = (await client.get("/api/v1/reviews")).json()
    assert listing["total"] == 2
    assert {i["status"] for i in listing["items"]} == {"completed"}
    usage = (await client.get("/api/v1/usage")).json()
    assert usage["plan"]["id"] == "free"
    assert usage["reviews"]["used"] == 2
    assert usage["reviews"]["remaining"] == usage["reviews"]["limit"] - 2
    stats = (await client.get("/api/v1/dashboard/stats")).json()
    assert stats["reviews_by_status"] == {"completed": 2}
    assert stats["findings_by_severity"]["critical"] == 1


async def test_upload_patch_file(client: httpx.AsyncClient) -> None:
    await signup(client)
    r = await client.post("/api/v1/reviews/upload", files={"file": ("change.patch", SAMPLE_DIFF.encode(), "text/x-patch")},
                          data={"title": ""})
    assert r.status_code == 201, r.text
    assert r.json()["source"] == "upload"
    assert r.json()["title"] == "change.patch"


async def test_github_pr_source(client: httpx.AsyncClient, fetcher: FakeDiffFetcher) -> None:
    await signup(client)
    r = await client.post("/api/v1/reviews", json={"source": "github", "pr_url": "https://github.com/octo/demo/pull/7"})
    assert r.status_code == 201, r.text
    assert r.json()["title"] == "octo/demo#7"
    assert fetcher.calls == [("octo", "demo", 7)]
    bad = await client.post("/api/v1/reviews", json={"source": "github", "pr_url": "https://evil.example/octo/demo/pull/7"})
    assert bad.status_code == 422
    missing = await client.post("/api/v1/reviews", json={"source": "github", "pr_url": "https://github.com/octo/demo/pull/8"})
    assert missing.status_code == 422


async def test_invalid_and_oversized_diffs(client: httpx.AsyncClient) -> None:
    await signup(client)
    assert (await client.post("/api/v1/reviews", json={"diff": "hello world"})).status_code == 422
    assert (await client.post("/api/v1/reviews", json={"diff": ""})).status_code == 400
    big = SAMPLE_DIFF + "".join(f"+line {i} {'x' * 80}\n" for i in range(1000))
    r = await client.post("/api/v1/reviews", json={"diff": big})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    usage = (await client.get("/api/v1/usage")).json()
    assert usage["reviews"]["used"] == 0, "rejected input must not consume quota"


async def test_follow_up_question_streams_and_is_metered(client: httpx.AsyncClient) -> None:
    await signup(client)
    rid, events = await run_review(client)
    fid = next(d["id"] for n, d in events if n == "finding")
    r = await client.post(f"/api/v1/reviews/{rid}/findings/{fid}/ask", json={"question": "How do I fix it?"})
    assert r.status_code == 200
    answer = parse_sse(r.text)
    assert answer[-1][0] == "done"
    text = "".join(d["text"] for n, d in answer if n == "token")
    assert "How do I fix it?" in text
    history = (await client.get(f"/api/v1/reviews/{rid}/findings/{fid}/followups")).json()
    assert len(history) == 1 and history[0]["question"] == "How do I fix it?"
    assert (await client.get("/api/v1/usage")).json()["followups"]["used"] == 1


async def test_projects_rules_feed_the_agent(client: httpx.AsyncClient) -> None:
    await signup(client)
    p = await client.post("/api/v1/projects", json={"name": "api", "rules": ["Do not use `fetchall()` without a LIMIT"]})
    assert p.status_code == 201
    _, events = await run_review(client, project_id=p.json()["id"])
    tools = [d for n, d in events if n == "tool" and d["name"] == "get_project_rules"]
    assert tools and tools[0]["summary"] == "1 rule(s)"
    assert any(d["title"].startswith("Project rule:") for n, d in events if n == "finding")
    upd = await client.put(f"/api/v1/projects/{p.json()['id']}/rules", json={"rules": []})
    assert upd.json()["rules"] == []


async def test_similar_past_findings_are_attached(client: httpx.AsyncClient) -> None:
    await signup(client)
    await run_review(client)
    _, events = await run_review(client)
    sql = next(d for n, d in events if n == "finding" and d["title"].startswith("SQL"))
    assert sql["similar"], "second review of the same bug should surface the first one"
    assert sql["similar"][0]["title"] == sql["title"]


async def test_audit_log_and_metrics(client: httpx.AsyncClient) -> None:
    await signup(client)
    rid, _ = await run_review(client)
    actions = [a["action"] for a in (await client.get("/api/v1/org/audit")).json()]
    assert {"auth.signup", "review.created", "review.completed"} <= set(actions)
    metrics = (await client.get("/metrics")).text
    assert "crs_reviews_total" in metrics and "crs_http_requests_total" in metrics


async def test_unknown_review_is_404(client: httpx.AsyncClient) -> None:
    await signup(client)
    assert (await client.get("/api/v1/reviews/doesnotexist")).status_code == 404
    assert (await client.get("/api/v1/reviews/doesnotexist/events")).status_code == 404


async def test_review_orphaned_by_a_crash_is_failed_and_refunded_once(client: httpx.AsyncClient,
                                                                      container: Container) -> None:
    from datetime import timedelta

    from sqlalchemy import update

    from app.db.models import Review, utcnow
    from app.services.reviews import STALE_RUN_S

    await signup(client)
    ids = [(await client.post("/api/v1/reviews", json={"title": t, "diff": SAMPLE_DIFF})).json()["id"]
           for t in ("old", "recent")]
    for rid, age in zip(ids, (STALE_RUN_S + 60, 60), strict=True):
        async with container.db.session() as s, s.begin():
            await s.execute(update(Review).where(Review.id == rid).values(
                status="running", started_at=utcnow() - timedelta(seconds=age)))

    async def used() -> int:
        return int((await client.get("/api/v1/usage")).json()["reviews"]["used"])

    assert await used() == 2
    assert await container.reviews.fail_stale() == 1
    assert await container.reviews.fail_stale() == 0
    assert await used() == 1
    assert (await client.get(f"/api/v1/reviews/{ids[0]}")).json()["status"] == "failed"
    assert (await client.get(f"/api/v1/reviews/{ids[1]}")).json()["status"] == "running"
