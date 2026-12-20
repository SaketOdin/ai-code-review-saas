"""Typed settings. Every variable is read from the environment with the ``CRS_`` prefix.

Defaults are chosen so that ``uvicorn app.main:app`` runs end to end with no keys and
no infrastructure: SQLite, in-memory rate limits/cache/vector index, the fake LLM and
the fake billing provider ("demo mode").
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_JWT_SECRET = "dev-only-insecure-jwt-secret-change-me-0000"
_DEV_WEBHOOK_SECRET = "whsec_dev_only_fake_secret"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CRS_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    log_json: bool = False

    # --- data and storage
    database_url: str = "sqlite+aiosqlite:///./crs.db"
    redis_url: str | None = None  # None -> in-memory rate limiter and cache
    vector_backend: Literal["memory", "pgvector"] = "memory"
    auto_create_schema: bool = True  # dev/test convenience; prod runs `alembic upgrade head`

    # --- auth
    jwt_secret: str = _DEV_JWT_SECRET
    jwt_issuer: str = "ai-code-review-saas"
    access_token_ttl_s: int = 15 * 60
    refresh_token_ttl_s: int = 14 * 24 * 3600
    cookie_secure: bool = False  # True behind HTTPS in prod
    cookie_domain: str | None = None
    login_attempts_per_minute: int = 10

    # --- AI agent service
    llm_provider: Literal["fake", "claude"] = "fake"
    claude_model: str = "claude-opus-5-5"
    claude_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    claude_max_tokens: int = 64000
    claude_max_turns: int = 8
    claude_refusal_fallback: bool = True
    claude_timeout_s: float = 600.0
    fake_llm_delay_ms: int = 15  # pacing of fake token stream, so the demo visibly streams

    # --- billing
    billing_provider: Literal["fake", "stripe"] = "fake"
    stripe_webhook_secret: str = _DEV_WEBHOOK_SECRET
    stripe_price_pro: str = "price_pro_placeholder"
    stripe_price_team: str = "price_team_placeholder"
    public_web_url: str = "http://localhost:3000"

    # --- inputs
    max_diff_bytes_hard: int = 2_000_000
    github_fetch_timeout_s: float = 10.0
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    @property
    def demo_mode(self) -> bool:
        return self.llm_provider == "fake" and self.billing_provider == "fake"

    @model_validator(mode="after")
    def _prod_requires_real_secrets(self) -> Settings:
        if self.env == "prod":
            if self.jwt_secret == _DEV_JWT_SECRET or len(self.jwt_secret) < 32:
                raise ValueError("CRS_JWT_SECRET must be set to a random value of >= 32 chars in prod")
            if self.billing_provider == "stripe" and self.stripe_webhook_secret == _DEV_WEBHOOK_SECRET:
                raise ValueError("CRS_STRIPE_WEBHOOK_SECRET must be set when billing_provider=stripe")
            if not self.cookie_secure:
                raise ValueError("CRS_COOKIE_SECURE must be true in prod")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
