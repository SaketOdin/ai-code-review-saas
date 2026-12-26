"""FastAPI application: the API gateway in front of the backend services."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.config import Settings, get_settings
from app.container import Container, build_container
from app.errors import AppError
from app.gateway import routes_app, routes_auth, routes_billing
from app.gateway.security import SAFE_METHODS, clear_auth_cookies
from app.observability import HTTP_LATENCY, HTTP_REQUESTS, configure_logging, log
from app.ports import WebhookSignatureError


def _error(status: int, code: str, message: str, details: dict[str, object] | None = None,
           headers: dict[str, str] | None = None) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details or {}}}
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store", **(headers or {})})


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        c = container or build_container(settings)
        await c.start()
        app.state.container = c
        log.info("startup", demo_mode=settings.demo_mode, llm=settings.llm_provider,
                 billing=settings.billing_provider, db=c.db.dialect)
        try:
            yield
        finally:
            await c.close()

    app = FastAPI(title="AI Code Review SaaS API", version="0.1.0", lifespan=lifespan)
    allowed_origins = {o.rstrip("/") for o in [*settings.cors_origins, settings.public_web_url]}

    app.add_middleware(
        CORSMiddleware, allow_origins=sorted(allowed_origins), allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Org-Id", "Authorization"],
    )

    @app.middleware("http")
    async def gateway_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id, path=request.url.path)
        # Defense in depth on top of SameSite cookies + CSRF tokens: browsers always send
        # Origin on cross-site unsafe requests; reject foreign ones outright.
        origin = request.headers.get("origin")
        if (request.method not in SAFE_METHODS and origin and origin.rstrip("/") not in allowed_origins
                and request.url.path != "/api/v1/billing/webhook"):
            return _error(403, "forbidden", "cross-origin request rejected", {"reason": "origin"})
        start = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        template = getattr(route, "path", "unmatched")
        HTTP_REQUESTS.labels(request.method, template, str(response.status_code)).inc()
        HTTP_LATENCY.labels(request.method, template).observe(time.perf_counter() - start)
        response.headers["X-Request-ID"] = request_id
        if response.status_code >= 500:
            log.error("request_failed", status=response.status_code, method=request.method)
        return response

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        response = _error(exc.status, exc.code, exc.message, exc.details, exc.headers)
        if getattr(request.state, "clear_auth_cookies", False):
            clear_auth_cookies(response, settings)
        return response

    @app.exception_handler(WebhookSignatureError)
    async def bad_signature(_: Request, exc: WebhookSignatureError) -> JSONResponse:
        return _error(400, "invalid_signature", str(exc))

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        issues = [{"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        return _error(422, "validation_error", "request validation failed", {"issues": issues})

    app.include_router(routes_auth.router)
    app.include_router(routes_app.router)
    app.include_router(routes_billing.router)

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"])
    async def readyz(request: Request) -> JSONResponse:
        c: Container = request.app.state.container
        db_ok = await c.db.ping()
        redis_ok = True
        if c.redis is not None:
            try:
                redis_ok = bool(await c.redis.ping())
            except Exception:
                redis_ok = False
        ok = db_ok and redis_ok
        return JSONResponse({"status": "ok" if ok else "degraded", "db": db_ok, "redis": redis_ok},
                            status_code=200 if ok else 503)

    @app.get("/metrics", tags=["ops"])
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/api/v1/meta", tags=["ops"])
    async def meta() -> dict[str, object]:
        return {
            "demo_mode": settings.demo_mode,
            "llm_provider": settings.llm_provider,
            "model": settings.claude_model if settings.llm_provider == "claude" else "fake-reviewer",
            "billing_provider": settings.billing_provider,
        }

    return app


app = create_app()
