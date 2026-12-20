"""API gateway: authentication, CSRF protection, org resolution and rate limiting.

Browser sessions use three cookies:

* ``crs_access``  - JWT access token, httpOnly, SameSite=Lax, 15 minutes.
* ``crs_refresh`` - opaque refresh token, httpOnly, SameSite=Strict, path-scoped to
  ``/api/v1/auth`` so it is only ever sent to the refresh/logout endpoints.
* ``crs_csrf``    - random token readable by JavaScript (not httpOnly).

Unsafe requests authenticated by cookie must echo ``crs_csrf`` in the ``X-CSRF-Token``
header (double-submit). A cross-site page cannot read the cookie, so it cannot forge the
header; SameSite=Lax is a second, independent layer. API clients that send
``Authorization: Bearer`` carry no ambient credentials and skip the CSRF check.
"""

from __future__ import annotations

import hmac
import math

from fastapi import Depends, Request, Response

from app.config import Settings
from app.container import Container
from app.domain.models import PLANS
from app.errors import Forbidden, RateLimited, Unauthorized
from app.observability import RATE_LIMITED
from app.services.auth import TokenPair
from app.services.workspace import OrgContext

ACCESS_COOKIE = "crs_access"
REFRESH_COOKIE = "crs_refresh"
CSRF_COOKIE = "crs_csrf"
CSRF_HEADER = "x-csrf-token"
ORG_HEADER = "x-org-id"
AUTH_COOKIE_PATH = "/api/v1/auth"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def container(request: Request) -> Container:
    c: Container = request.app.state.container
    return c


def set_auth_cookies(response: Response, pair: TokenPair, settings: Settings) -> None:
    common = {"secure": settings.cookie_secure, "domain": settings.cookie_domain}
    response.set_cookie(ACCESS_COOKIE, pair.access_token, max_age=pair.access_expires_in, httponly=True,
                        samesite="lax", path="/", **common)  # type: ignore[arg-type]
    response.set_cookie(REFRESH_COOKIE, pair.refresh_token, max_age=settings.refresh_token_ttl_s,
                        httponly=True, samesite="strict", path=AUTH_COOKIE_PATH, **common)  # type: ignore[arg-type]
    response.set_cookie(CSRF_COOKIE, pair.csrf_token, max_age=settings.refresh_token_ttl_s, httponly=False,
                        samesite="lax", path="/", **common)  # type: ignore[arg-type]


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    for name, path in ((ACCESS_COOKIE, "/"), (REFRESH_COOKIE, AUTH_COOKIE_PATH), (CSRF_COOKIE, "/")):
        response.delete_cookie(name, path=path, domain=settings.cookie_domain)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def check_csrf(request: Request) -> None:
    if request.method in SAFE_METHODS:
        return
    cookie = request.cookies.get(CSRF_COOKIE, "")
    header = request.headers.get(CSRF_HEADER, "")
    if not cookie or not header or not hmac.compare_digest(cookie, header):
        raise Forbidden("missing or invalid CSRF token", details={"reason": "csrf"})


async def current_user_id(request: Request, c: Container = Depends(container)) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token, via_cookie = auth[7:].strip(), False
    else:
        token, via_cookie = request.cookies.get(ACCESS_COOKIE, ""), True
    if not token:
        raise Unauthorized("not signed in")
    claims = c.auth.decode_access_token(token)
    if via_cookie:
        check_csrf(request)
    user_id: str = claims["sub"]
    request.state.user_id = user_id
    return user_id


async def rate_limit(c: Container, key: str, per_minute: int, scope: str) -> None:
    allowed, retry_after = await c.limiter.allow(key, per_minute)
    if not allowed:
        RATE_LIMITED.labels(scope).inc()
        raise RateLimited("too many requests; slow down",
                          headers={"Retry-After": str(max(1, math.ceil(retry_after)))})


async def org_context(
    request: Request, user_id: str = Depends(current_user_id), c: Container = Depends(container)
) -> OrgContext:
    """Resolve the active org (``X-Org-Id`` header, else the first membership) and apply the
    per-user, per-plan token bucket."""
    ctx = await c.workspace.resolve_context(user_id, request.headers.get(ORG_HEADER) or None)
    await rate_limit(c, f"user:{user_id}", PLANS[ctx.plan_id].requests_per_minute, "user")
    request.state.org_id = ctx.org_id
    return ctx
