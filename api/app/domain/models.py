"""Pure domain types: no I/O, no framework imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Severity(StrEnum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"
    info = "info"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


_SEVERITY_RANK = {
    Severity.critical: 0,
    Severity.high: 1,
    Severity.medium: 2,
    Severity.low: 3,
    Severity.info: 4,
}

CATEGORIES = (
    "security",
    "correctness",
    "concurrency",
    "performance",
    "error-handling",
    "maintainability",
    "testing",
)


class Role(StrEnum):
    owner = "owner"
    admin = "admin"
    member = "member"

    def at_least(self, other: Role) -> bool:
        order = {Role.member: 0, Role.admin: 1, Role.owner: 2}
        return order[self] >= order[other]


class ReviewStatus(StrEnum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"


@dataclass(frozen=True)
class FindingDraft:
    """A finding as produced by the reviewer, before persistence."""

    file: str
    line: int
    severity: Severity
    category: str
    title: str
    explanation: str
    suggestion: str = ""
    end_line: int | None = None

    def sort_key(self) -> tuple[int, str, int]:
        return (self.severity.rank, self.file, self.line)


# ----------------------------------------------------------------------- reviewer events
# The AI agent service yields these; the gateway turns them into SSE frames.


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCalled:
    name: str
    summary: str


@dataclass(frozen=True)
class FindingReported:
    finding: FindingDraft


@dataclass(frozen=True)
class ReviewFinished:
    stop_reason: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    truncated: bool = False


@dataclass(frozen=True)
class ReviewFailed:
    reason: str  # "refusal" | "provider_error" | ...
    message: str


ReviewEvent = TextDelta | ToolCalled | FindingReported | ReviewFinished | ReviewFailed


# ------------------------------------------------------------------------------ plans


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    monthly_price_usd: int
    reviews_per_month: int
    followups_per_month: int
    requests_per_minute: int
    max_diff_kb: int
    max_seats: int
    features: tuple[str, ...] = field(default_factory=tuple)


PLANS: dict[str, Plan] = {
    "free": Plan(
        id="free", name="Free", monthly_price_usd=0, reviews_per_month=20, followups_per_month=40,
        requests_per_minute=30, max_diff_kb=64, max_seats=1,
        features=("Paste a diff or public PR URL", "Severity-ranked findings", "Project review rules"),
    ),
    "pro": Plan(
        id="pro", name="Pro", monthly_price_usd=19, reviews_per_month=400, followups_per_month=2000,
        requests_per_minute=120, max_diff_kb=512, max_seats=1,
        features=("Everything in Free", "Follow-up questions", "Similar past findings", "Larger diffs"),
    ),
    "team": Plan(
        id="team", name="Team", monthly_price_usd=79, reviews_per_month=2500, followups_per_month=10000,
        requests_per_minute=300, max_diff_kb=1024, max_seats=25,
        features=("Everything in Pro", "Shared org workspace", "Roles and audit log"),
    ),
}

METRIC_REVIEWS = "reviews"
METRIC_FOLLOWUPS = "followups"


def plan_limit(plan: Plan, metric: str) -> int:
    if metric == METRIC_REVIEWS:
        return plan.reviews_per_month
    if metric == METRIC_FOLLOWUPS:
        return plan.followups_per_month
    raise ValueError(f"unknown metric {metric!r}")
