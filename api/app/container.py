"""Composition root: the only module that knows which adapter backs each port.

Settings pick the adapters (SQLite vs Postgres, memory vs Redis, memory vs pgvector,
fake vs Claude, fake vs Stripe). Tests build the same graph with overrides, so the API
tests exercise the real services and gateway without infrastructure or network.
"""

from __future__ import annotations

from dataclasses import dataclass

from redis.asyncio import Redis
from sqlalchemy.exc import SQLAlchemyError

from app.adapters.billing_fake import FakeBillingProvider
from app.adapters.cache import MemoryCache, RedisCache
from app.adapters.github import GitHubDiffFetcher
from app.adapters.llm_fake import FakeReviewer
from app.adapters.ratelimit import MemoryTokenBucket, RedisTokenBucket
from app.adapters.vectors import HashingEmbedder, MemoryVectorIndex, PgVectorIndex
from app.config import Settings
from app.db.session import Database
from app.observability import log
from app.ports import BillingProvider, Cache, DiffFetcher, RateLimiter, ReviewerLLM, VectorIndex
from app.services.auth import AuthService
from app.services.billing import BillingService
from app.services.hub import ReviewHub
from app.services.reviews import ReviewService
from app.services.workspace import WorkspaceService


@dataclass
class Container:
    settings: Settings
    db: Database
    cache: Cache
    limiter: RateLimiter
    llm: ReviewerLLM
    billing_provider: BillingProvider
    auth: AuthService
    workspace: WorkspaceService
    billing: BillingService
    reviews: ReviewService
    redis: Redis | None = None

    async def start(self) -> None:
        if self.settings.auto_create_schema:
            await self.db.create_all()
        try:
            await self.reviews.fail_stale()
        except SQLAlchemyError:  # e.g. migrations not applied yet; reviews are also checked when opened
            log.exception("stale_review_sweep_failed")

    async def close(self) -> None:
        await self.reviews.hub.shutdown()
        await self.llm.close()
        await self.db.dispose()
        if self.redis is not None:
            await self.redis.aclose()


def build_llm(settings: Settings) -> ReviewerLLM:
    if settings.llm_provider == "claude":
        from app.adapters.llm_claude import ClaudeReviewer

        return ClaudeReviewer(
            model=settings.claude_model, effort=settings.claude_effort, max_tokens=settings.claude_max_tokens,
            max_turns=settings.claude_max_turns, refusal_fallback=settings.claude_refusal_fallback,
        )
    return FakeReviewer(delay_ms=settings.fake_llm_delay_ms)


def build_billing_provider(settings: Settings) -> BillingProvider:
    if settings.billing_provider == "stripe":
        from app.adapters.billing_stripe import StripeBillingProvider

        return StripeBillingProvider(
            settings.stripe_webhook_secret,
            {"pro": settings.stripe_price_pro, "team": settings.stripe_price_team},
        )
    return FakeBillingProvider(settings.stripe_webhook_secret, settings.public_web_url)


def build_container(
    settings: Settings,
    *,
    llm: ReviewerLLM | None = None,
    billing_provider: BillingProvider | None = None,
    fetcher: DiffFetcher | None = None,
) -> Container:
    db = Database(settings.database_url)
    redis: Redis | None = Redis.from_url(settings.redis_url) if settings.redis_url else None
    cache: Cache = RedisCache(redis) if redis is not None else MemoryCache()
    limiter: RateLimiter = RedisTokenBucket(redis) if redis is not None else MemoryTokenBucket()
    index: VectorIndex = (
        PgVectorIndex(db.engine) if settings.vector_backend == "pgvector" else MemoryVectorIndex()
    )
    llm = llm or build_llm(settings)
    provider = billing_provider or build_billing_provider(settings)
    billing = BillingService(db, provider, settings.public_web_url)
    reviews = ReviewService(
        db, llm, billing, index, HashingEmbedder(),
        fetcher or GitHubDiffFetcher(cache, settings.github_fetch_timeout_s, settings.max_diff_bytes_hard),
        ReviewHub(),
    )
    return Container(
        settings=settings, db=db, cache=cache, limiter=limiter, llm=llm, billing_provider=provider,
        auth=AuthService(db, settings), workspace=WorkspaceService(db), billing=billing, reviews=reviews,
        redis=redis,
    )
