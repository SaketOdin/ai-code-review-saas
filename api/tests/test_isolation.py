"""Multi-tenant isolation: one org can never read or act on another org's data."""

from __future__ import annotations

from typing import Any

from tests.conftest import make_client, run_review, signup


async def test_user_b_cannot_access_user_a_data(app: Any) -> None:
    async with make_client(app) as a, make_client(app) as b:
        await signup(a, "alice@example.com")
        await signup(b, "bob@example.com")
        project = (await a.post("/api/v1/projects", json={"name": "secret", "rules": ["no `print(`"]})).json()
        rid, events = await run_review(a, project_id=project["id"])
        fid = next(d["id"] for n, d in events if n == "finding")
        a_org = (await a.get("/api/v1/me")).json()["active_org_id"]

        # Direct object access by id: 404 (not 403), so ids cannot be probed for existence.
        assert (await b.get(f"/api/v1/reviews/{rid}")).status_code == 404
        assert (await b.get(f"/api/v1/reviews/{rid}/events")).status_code == 404
        assert (await b.post(f"/api/v1/reviews/{rid}/findings/{fid}/ask", json={"question": "?"})).status_code == 404
        assert (await b.get(f"/api/v1/reviews/{rid}/findings/{fid}/followups")).status_code == 404
        assert (await b.get(f"/api/v1/projects/{project['id']}")).status_code == 404
        put = await b.put(f"/api/v1/projects/{project['id']}/rules", json={"rules": []})
        assert put.status_code == 404

        # Listings are scoped.
        assert (await b.get("/api/v1/reviews")).json() == {"items": [], "total": 0}
        assert (await b.get("/api/v1/projects")).json() == []
        assert all(v == 0 for v in (await b.get("/api/v1/dashboard/stats")).json()["findings_by_severity"].values())
        assert (await b.get("/api/v1/usage")).json()["reviews"]["used"] == 0

        # Selecting A's org explicitly does not help: B is not a member.
        b.headers["X-Org-Id"] = a_org
        assert (await b.get("/api/v1/reviews")).status_code == 404
        assert (await b.get(f"/api/v1/reviews/{rid}")).status_code == 404
        assert (await b.get("/api/v1/org/audit")).status_code == 404
        del b.headers["X-Org-Id"]

        # B cannot attach A's project to its own review.
        r = await b.post("/api/v1/reviews", json={"diff": "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+x\n",
                                                  "project_id": project["id"]})
        assert r.status_code == 404


async def test_similar_findings_never_cross_tenants(app: Any) -> None:
    async with make_client(app) as a, make_client(app) as b:
        await signup(a, "alice@example.com")
        await signup(b, "bob@example.com")
        await run_review(a)
        _, events = await run_review(b)
        for name, data in events:
            if name == "finding":
                assert data["similar"] == [], "B must not see A's past findings"
        _, again = await run_review(a)
        assert any(d["similar"] for n, d in again if n == "finding"), "A still sees its own history"
