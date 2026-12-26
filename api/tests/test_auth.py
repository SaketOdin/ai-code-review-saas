"""Auth: argon2 passwords, JWT access cookies, rotating refresh tokens, CSRF, roles."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest

from app.config import Settings
from app.container import Container
from tests.conftest import make_client, signup


async def test_signup_sets_httponly_cookies_and_hashes_password(client: httpx.AsyncClient,
                                                                container: Container) -> None:
    r = await client.post("/api/v1/auth/signup", json={"email": "Alice@Example.com", "password": "correct horse battery"})
    assert r.status_code == 201
    set_cookie = "\n".join(r.headers.get_list("set-cookie"))
    assert "crs_access=" in set_cookie and "crs_refresh=" in set_cookie and "crs_csrf=" in set_cookie
    for line in r.headers.get_list("set-cookie"):
        if line.startswith(("crs_access=", "crs_refresh=")):
            assert "HttpOnly" in line
        if line.startswith("crs_refresh="):
            assert "Path=/api/v1/auth" in line and "SameSite=strict" in line
        if line.startswith("crs_csrf="):
            assert "HttpOnly" not in line
    from sqlalchemy import select

    from app.db.models import User

    async with container.db.session() as s:
        user = await s.scalar(select(User).where(User.email == "alice@example.com"))
    assert user is not None and user.password_hash.startswith("$argon2id$")


async def test_signup_validation(client: httpx.AsyncClient) -> None:
    await signup(client)
    dup = await client.post("/api/v1/auth/signup", json={"email": "alice@example.com", "password": "another long pw"})
    assert dup.status_code == 409
    weak = await client.post("/api/v1/auth/signup", json={"email": "bob@example.com", "password": "short"})
    assert weak.status_code == 400
    bad = await client.post("/api/v1/auth/signup", json={"email": "not-an-email", "password": "long enough pw"})
    assert bad.status_code == 400


async def test_login_and_me(app: Any) -> None:
    async with make_client(app) as a:
        await signup(a)
    async with make_client(app) as b:
        wrong = await b.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": "wrong password"})
        assert wrong.status_code == 401
        unknown = await b.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "whatever pw"})
        assert unknown.status_code == 401
        assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]
        ok = await b.post("/api/v1/auth/login", json={"email": "alice@example.com", "password": "correct horse battery"})
        assert ok.status_code == 200
        me = (await b.get("/api/v1/me")).json()
        assert me["user"]["email"] == "alice@example.com"
        assert me["role"] == "owner" and me["orgs"][0]["plan"] == "free"


async def test_unauthenticated_requests_are_rejected(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/me")).status_code == 401
    assert (await client.get("/api/v1/reviews")).status_code == 401


async def test_csrf_required_for_cookie_authenticated_writes(client: httpx.AsyncClient) -> None:
    await signup(client)
    token = client.headers.pop("X-CSRF-Token")
    r = await client.post("/api/v1/projects", json={"name": "p"})
    assert r.status_code == 403 and r.json()["error"]["details"]["reason"] == "csrf"
    r = await client.post("/api/v1/projects", json={"name": "p"}, headers={"X-CSRF-Token": "forged"})
    assert r.status_code == 403
    r = await client.post("/api/v1/projects", json={"name": "p"}, headers={"X-CSRF-Token": token})
    assert r.status_code == 201
    assert (await client.get("/api/v1/projects")).status_code == 200, "safe methods need no CSRF token"


async def test_cross_origin_writes_rejected(client: httpx.AsyncClient) -> None:
    await signup(client)
    r = await client.post("/api/v1/projects", json={"name": "p"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["details"]["reason"] == "origin"
    ok = await client.post("/api/v1/projects", json={"name": "p"}, headers={"Origin": "http://localhost:3000"})
    assert ok.status_code == 201


async def test_bearer_token_for_api_clients_skips_csrf(app: Any) -> None:
    async with make_client(app) as a:
        await signup(a)
    async with make_client(app) as api:
        tok = (await api.post("/api/v1/auth/token", json={"email": "alice@example.com",
                                                          "password": "correct horse battery"})).json()
        assert "set-cookie" not in tok
        r = await api.post("/api/v1/projects", json={"name": "cli"},
                           headers={"Authorization": f"Bearer {tok['access_token']}"})
        assert r.status_code == 201


async def test_expired_and_tampered_access_tokens(client: httpx.AsyncClient, settings: Settings) -> None:
    body = await signup(client)
    now = datetime.now(UTC)
    expired = jwt.encode({"sub": body["user"]["id"], "iss": settings.jwt_issuer, "typ": "access",
                          "iat": int((now - timedelta(hours=1)).timestamp()),
                          "exp": int((now - timedelta(minutes=1)).timestamp())}, settings.jwt_secret, algorithm="HS256")
    r = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401 and r.json()["error"]["details"]["reason"] == "expired"
    forged = jwt.encode({"sub": body["user"]["id"], "iss": settings.jwt_issuer, "typ": "access",
                         "iat": int(now.timestamp()), "exp": int((now + timedelta(minutes=5)).timestamp())},
                        "not-the-secret-but-long-enough-0000000", algorithm="HS256")
    assert (await client.get("/api/v1/me", headers={"Authorization": f"Bearer {forged}"})).status_code == 401


async def test_refresh_rotation_and_reuse_detection(client: httpx.AsyncClient) -> None:
    await signup(client)
    old_refresh = client.cookies.get("crs_refresh", path="/api/v1/auth")
    r1 = await client.post("/api/v1/auth/refresh")
    assert r1.status_code == 200
    new_refresh = client.cookies.get("crs_refresh", path="/api/v1/auth")
    assert new_refresh and new_refresh != old_refresh

    # An attacker replays the stolen, already-rotated token: the whole family is revoked.
    async with httpx.AsyncClient(transport=client._transport, base_url="http://testserver") as attacker:
        attacker.cookies.set("crs_refresh", old_refresh or "", path="/api/v1/auth")
        replay = await attacker.post("/api/v1/auth/refresh")
        assert replay.status_code == 401
        assert "reuse" in replay.json()["error"]["message"]
    r2 = await client.post("/api/v1/auth/refresh")
    assert r2.status_code == 401, "the legitimate session's newer token was revoked too"


async def test_logout_revokes_refresh_token(client: httpx.AsyncClient) -> None:
    await signup(client)
    refresh = client.cookies.get("crs_refresh", path="/api/v1/auth")
    assert (await client.post("/api/v1/auth/logout")).status_code == 204
    client.cookies.set("crs_refresh", refresh or "", path="/api/v1/auth")
    assert (await client.post("/api/v1/auth/refresh")).status_code == 401


async def test_login_rate_limited_per_ip(app: Any, settings: Settings) -> None:
    settings.login_attempts_per_minute = 3
    async with make_client(app) as c:
        codes = [
            (await c.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "wrong password"})).status_code
            for _ in range(5)
        ]
    assert codes[:3] == [401, 401, 401]
    assert codes[3] == 429


@pytest.mark.parametrize("role,expected", [("member", 403), ("admin", 200)])
async def test_roles_gate_admin_endpoints(app: Any, role: str, expected: int) -> None:
    from dataclasses import replace

    from app.domain import models

    original = models.PLANS["free"]
    models.PLANS["free"] = replace(original, max_seats=5)
    try:
        async with make_client(app) as owner, make_client(app) as other:
            await signup(owner, "owner@example.com")
            await signup(other, "dev@example.com")
            r = await owner.post("/api/v1/org/members", json={"email": "dev@example.com", "role": role})
            assert r.status_code == 201, r.text
            owner_org = (await owner.get("/api/v1/me")).json()["active_org_id"]
            other.headers["X-Org-Id"] = owner_org
            assert (await other.get("/api/v1/org/audit")).status_code == expected
            members = (await other.get("/api/v1/org/members")).json()
            assert {m["email"] for m in members} == {"owner@example.com", "dev@example.com"}
    finally:
        models.PLANS["free"] = original


async def test_seat_limit_enforced(app: Any) -> None:
    async with make_client(app) as owner, make_client(app) as other:
        await signup(owner, "owner@example.com")
        await signup(other, "dev@example.com")
        r = await owner.post("/api/v1/org/members", json={"email": "dev@example.com", "role": "member"})
        assert r.status_code == 400 and "seat" in r.json()["error"]["message"]


async def test_failed_refresh_clears_auth_cookies(client: httpx.AsyncClient) -> None:
    client.cookies.set("crs_refresh", "not-a-token", path="/api/v1/auth")
    r = await client.post("/api/v1/auth/refresh")
    assert r.status_code == 401
    cleared = [c.split("=", 1)[0] for c in r.headers.get_list("set-cookie") if "Max-Age=0" in c]
    assert sorted(cleared) == ["crs_access", "crs_csrf", "crs_refresh"]
