"""Request/response models for the public API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class SignupIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)
    org_name: str | None = Field(default=None, max_length=200)


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=256)


class UserOut(BaseModel):
    id: str
    email: str


class OrgOut(BaseModel):
    id: str
    name: str
    role: str
    plan: str


class SessionOut(BaseModel):
    user: UserOut
    csrf_token: str
    expires_in: int


class TokenOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class MeOut(BaseModel):
    user: UserOut
    orgs: list[OrgOut]
    active_org_id: str
    role: str


class MemberIn(BaseModel):
    email: str = Field(max_length=320)
    role: Literal["owner", "admin", "member"] = "member"


class MemberOut(BaseModel):
    user_id: str
    email: str
    role: str


class ProjectIn(BaseModel):
    name: str = Field(max_length=200)
    rules: list[str] = Field(default_factory=list, max_length=30)


class RulesIn(BaseModel):
    rules: list[str] = Field(max_length=30)


class ProjectOut(BaseModel):
    id: str
    name: str
    rules: list[str]
    created_at: datetime


class ReviewIn(BaseModel):
    title: str = Field(default="", max_length=300)
    source: Literal["paste", "github"] = "paste"
    diff: str | None = None
    pr_url: str | None = Field(default=None, max_length=500)
    project_id: str | None = None


class ReviewSummaryOut(BaseModel):
    id: str
    title: str
    source: str
    source_ref: str | None
    status: str
    files_changed: int
    findings: int
    project_id: str | None
    created_at: datetime
    completed_at: datetime | None


class ReviewListOut(BaseModel):
    items: list[ReviewSummaryOut]
    total: int


class SimilarOut(BaseModel):
    review_id: str
    title: str
    file: str
    severity: str
    score: float


class FindingOut(BaseModel):
    id: str
    review_id: str
    file: str
    line: int
    end_line: int | None
    severity: str
    category: str
    title: str
    explanation: str
    suggestion: str
    line_verified: bool
    similar: list[SimilarOut] = Field(default_factory=list)


class ReviewDetailOut(ReviewSummaryOut):
    summary: str
    model: str | None
    stop_reason: str | None
    error: str | None
    input_tokens: int
    output_tokens: int
    diff: str
    findings_list: list[FindingOut]


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class FollowUpOut(BaseModel):
    id: str
    question: str
    answer: str
    created_at: datetime


class MetricOut(BaseModel):
    used: int
    limit: int
    remaining: int


class PlanOut(BaseModel):
    id: str
    name: str
    monthly_price_usd: int
    reviews_per_month: int
    followups_per_month: int
    requests_per_minute: int
    max_diff_kb: int
    max_seats: int
    features: list[str]


class UsageOut(BaseModel):
    plan: PlanOut
    period: str
    resets_at: datetime
    reviews: MetricOut
    followups: MetricOut


class CheckoutIn(BaseModel):
    plan: Literal["pro", "team"]


class CheckoutOut(BaseModel):
    url: str


class FakeCompleteIn(BaseModel):
    session_id: str = Field(max_length=100)


class AuditOut(BaseModel):
    id: str
    action: str
    actor_user_id: str | None
    target_type: str | None
    target_id: str | None
    details: dict[str, object]
    created_at: datetime
