"""Ports: the interfaces the services depend on. Adapters live in ``app.adapters``.

Only ``app.container`` decides which adapter backs each port.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.domain.diff import ParsedDiff
from app.domain.models import FindingDraft, ReviewEvent

# ----------------------------------------------------------------------- AI agent service


@dataclass(frozen=True)
class SimilarFinding:
    review_id: str
    title: str
    file: str
    severity: str
    score: float


class ReviewTools(Protocol):
    """Read-only tools the reviewer agent may call. Bound to one review + tenant."""

    def get_file_context(self, path: str, start_line: int, end_line: int) -> str: ...

    async def get_project_rules(self) -> list[str]: ...

    async def search_similar_findings(self, query: str, limit: int) -> list[SimilarFinding]: ...


@dataclass(frozen=True)
class ReviewRequest:
    review_id: str
    title: str
    diff: ParsedDiff
    rules: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class FollowUpRequest:
    finding: FindingDraft
    diff_context: str
    question: str
    history: list[dict[str, str]] = field(default_factory=list)


class ReviewerLLM(Protocol):
    name: str

    def review(self, req: ReviewRequest, tools: ReviewTools) -> AsyncIterator[ReviewEvent]: ...

    def follow_up(self, req: FollowUpRequest) -> AsyncIterator[ReviewEvent]: ...

    async def close(self) -> None: ...


# ------------------------------------------------------------------------------ billing


@dataclass(frozen=True)
class CheckoutSession:
    id: str
    url: str


@dataclass(frozen=True)
class BillingEvent:
    id: str
    type: str
    data: dict[str, Any]


class WebhookSignatureError(Exception):
    pass


class BillingProvider(Protocol):
    name: str

    async def create_checkout_session(
        self, *, org_id: str, plan_id: str, customer_email: str, success_url: str, cancel_url: str
    ) -> CheckoutSession: ...

    async def cancel_subscription(self, subscription_id: str) -> None:
        """Cancel now. An already cancelled or unknown subscription is not an error."""
        ...

    def parse_webhook(self, payload: bytes, signature_header: str | None) -> BillingEvent:
        """Verify the signature and return the event. Raise ``WebhookSignatureError``."""
        ...


# ----------------------------------------------------------------------- infrastructure


class RateLimiter(Protocol):
    async def allow(self, key: str, per_minute: int) -> tuple[bool, float]:
        """Return (allowed, retry_after_seconds)."""
        ...


class Cache(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, ttl_s: int) -> None: ...


class VectorIndex(Protocol):
    """Similar-past-findings retrieval, always scoped to one org (tenant)."""

    async def add(self, org_id: str, item_id: str, review_id: str, vector: list[float],
                  payload: dict[str, str]) -> None: ...

    async def search(self, org_id: str, vector: list[float], limit: int,
                     exclude_review: str | None = None) -> list[SimilarFinding]: ...


class DiffFetcher(Protocol):
    async def fetch_pr_diff(self, owner: str, repo: str, number: int) -> str: ...
