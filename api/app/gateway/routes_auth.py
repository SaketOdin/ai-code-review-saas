"""Auth routes: signup, login, token (API clients), refresh, logout, me."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from app.container import Container
from app.db.models import User
from app.errors import Unauthorized
from app.gateway.schemas import LoginIn, MeOut, OrgOut, SessionOut, SignupIn, TokenOut, UserOut
from app.gateway.security import (
    REFRESH_COOKIE,
    clear_auth_cookies,
    client_ip,
    container,
    current_user_id,
    org_context,
    rate_limit,
    set_auth_cookies,
)
from app.services import audit
from app.services.workspace import OrgContext

router = APIRouter(prefix="/api/v1", tags=["auth"])


@router.post("/auth/signup", response_model=SessionOut, status_code=201)
async def signup(body: SignupIn, request: Request, response: Response,
                 c: Container = Depends(container)) -> SessionOut:
    await rate_limit(c, f"signup:{client_ip(request)}", c.settings.login_attempts_per_minute, "signup")
    user = await c.auth.signup(body.email, body.password, body.org_name)
    pair = await c.auth.issue_tokens(user.id)
    set_auth_cookies(response, pair, c.settings)
    return SessionOut(user=UserOut(id=user.id, email=user.email), csrf_token=pair.csrf_token,
                      expires_in=pair.access_expires_in)


@router.post("/auth/login", response_model=SessionOut)
async def login(body: LoginIn, request: Request, response: Response,
                c: Container = Depends(container)) -> SessionOut:
    await rate_limit(c, f"login:{client_ip(request)}", c.settings.login_attempts_per_minute, "login")
    user = await c.auth.authenticate(body.email, body.password)
    pair = await c.auth.issue_tokens(user.id)
    async with c.db.session() as s, s.begin():
        audit.record(s, "auth.login", org_id=None, actor_user_id=user.id, target_type="user",
                     target_id=user.id, details={"ip": client_ip(request)})
    set_auth_cookies(response, pair, c.settings)
    return SessionOut(user=UserOut(id=user.id, email=user.email), csrf_token=pair.csrf_token,
                      expires_in=pair.access_expires_in)


@router.post("/auth/token", response_model=TokenOut)
async def token(body: LoginIn, request: Request, c: Container = Depends(container)) -> TokenOut:
    """Password grant for scripts/CLIs: returns a bearer access token, sets no cookies."""
    await rate_limit(c, f"login:{client_ip(request)}", c.settings.login_attempts_per_minute, "login")
    user = await c.auth.authenticate(body.email, body.password)
    return TokenOut(access_token=c.auth.create_access_token(user.id), expires_in=c.settings.access_token_ttl_s)


@router.post("/auth/refresh", response_model=SessionOut)
async def refresh(request: Request, response: Response, c: Container = Depends(container)) -> SessionOut:
    raw = request.cookies.get(REFRESH_COOKIE)
    if not raw:
        raise Unauthorized("no refresh token")
    try:
        user_id, pair = await c.auth.rotate_refresh_token(raw)
    except Unauthorized:
        request.state.clear_auth_cookies = True  # the error handler builds the response, not this route
        raise
    async with c.db.session() as s:
        user = await s.get(User, user_id)
    if user is None:
        request.state.clear_auth_cookies = True
        raise Unauthorized("account no longer exists")
    set_auth_cookies(response, pair, c.settings)
    return SessionOut(user=UserOut(id=user.id, email=user.email), csrf_token=pair.csrf_token,
                      expires_in=pair.access_expires_in)


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, response: Response, c: Container = Depends(container)) -> Response:
    raw = request.cookies.get(REFRESH_COOKIE)
    if raw:
        await c.auth.revoke_refresh_token(raw)
    clear_auth_cookies(response, c.settings)
    response.status_code = 204
    return response


@router.get("/me", response_model=MeOut)
async def me(ctx: OrgContext = Depends(org_context), user_id: str = Depends(current_user_id),
             c: Container = Depends(container)) -> MeOut:
    orgs = await c.workspace.list_orgs(user_id)
    return MeOut(
        user=UserOut(id=ctx.user_id, email=ctx.email),
        orgs=[OrgOut(id=o.id, name=o.name, role=role, plan=o.plan_id) for o, role in orgs],
        active_org_id=ctx.org_id,
        role=ctx.role.value,
    )
