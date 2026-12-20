"""Orgs, memberships and projects (business logic API)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.db.models import Membership, Org, Project, User
from app.db.session import Database
from app.domain.models import PLANS, Role
from app.errors import BadRequest, Conflict, Forbidden, NotFound
from app.services import audit

MAX_RULES = 30
MAX_RULE_LEN = 300


@dataclass(frozen=True)
class OrgContext:
    """Who is calling, and in which org. Resolved by the gateway for every request."""

    user_id: str
    email: str
    org_id: str
    role: Role
    plan_id: str

    def require(self, role: Role) -> None:
        if not self.role.at_least(role):
            raise Forbidden(f"requires the {role.value} role")


class WorkspaceService:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def resolve_context(self, user_id: str, org_id: str | None) -> OrgContext:
        async with self._db.session() as s:
            q = (select(Membership, Org, User)
                 .join(Org, Org.id == Membership.org_id)
                 .join(User, User.id == Membership.user_id)
                 .where(Membership.user_id == user_id))
            if org_id:
                q = q.where(Membership.org_id == org_id)
            row = (await s.execute(q.order_by(Membership.created_at).limit(1))).first()
        if row is None:
            # Same answer whether the org does not exist or the user is not a member.
            raise NotFound("organization not found") if org_id else Forbidden("no organization membership")
        m, org, user = row
        return OrgContext(user_id=user.id, email=user.email, org_id=org.id, role=Role(m.role), plan_id=org.plan_id)

    async def list_orgs(self, user_id: str) -> list[tuple[Org, str]]:
        async with self._db.session() as s:
            rows = await s.execute(
                select(Org, Membership.role).join(Membership, Membership.org_id == Org.id)
                .where(Membership.user_id == user_id).order_by(Membership.created_at)
            )
            return [(o, r) for o, r in rows]

    async def list_members(self, ctx: OrgContext) -> list[tuple[str, str, str]]:
        async with self._db.session() as s:
            rows = await s.execute(
                select(User.id, User.email, Membership.role).join(Membership, Membership.user_id == User.id)
                .where(Membership.org_id == ctx.org_id).order_by(Membership.created_at)
            )
            return [(a, b, c) for a, b, c in rows]

    async def add_member(self, ctx: OrgContext, email: str, role: Role) -> None:
        """Add an existing user to the org. (Email invitations are out of scope.)"""
        ctx.require(Role.admin)
        if role == Role.owner and ctx.role != Role.owner:
            raise Forbidden("only an owner can add another owner")
        plan = PLANS[ctx.plan_id]
        async with self._db.session() as s, s.begin():
            seats = await s.scalar(select(func.count()).select_from(Membership)
                                   .where(Membership.org_id == ctx.org_id)) or 0
            if seats >= plan.max_seats:
                raise BadRequest(f"the {plan.name} plan allows {plan.max_seats} seat(s); upgrade to add members")
            user = await s.scalar(select(User).where(User.email == email.strip().lower()))
            if user is None:
                raise NotFound("no user with that email; ask them to sign up first")
            s.add(Membership(org_id=ctx.org_id, user_id=user.id, role=role.value))
            try:
                await s.flush()
            except IntegrityError:
                raise Conflict("user is already a member") from None
            audit.record(s, "org.member_added", org_id=ctx.org_id, actor_user_id=ctx.user_id,
                         target_type="user", target_id=user.id, details={"role": role.value})

    # ------------------------------------------------------------------ projects

    @staticmethod
    def _clean_rules(rules: list[str]) -> list[str]:
        cleaned = [r.strip()[:MAX_RULE_LEN] for r in rules if r.strip()]
        if len(cleaned) > MAX_RULES:
            raise BadRequest(f"at most {MAX_RULES} rules per project")
        return cleaned

    async def create_project(self, ctx: OrgContext, name: str, rules: list[str]) -> Project:
        if not name.strip():
            raise BadRequest("project name is required")
        p = Project(org_id=ctx.org_id, name=name.strip()[:200], rules=self._clean_rules(rules))
        async with self._db.session() as s, s.begin():
            s.add(p)
            await s.flush()
            audit.record(s, "project.created", org_id=ctx.org_id, actor_user_id=ctx.user_id,
                         target_type="project", target_id=p.id)
        return p

    async def list_projects(self, ctx: OrgContext) -> list[Project]:
        async with self._db.session() as s:
            rows = await s.scalars(select(Project).where(Project.org_id == ctx.org_id).order_by(Project.name))
            return list(rows)

    async def get_project(self, ctx: OrgContext, project_id: str) -> Project:
        async with self._db.session() as s:
            p = await s.scalar(select(Project).where(Project.id == project_id, Project.org_id == ctx.org_id))
        if p is None:
            raise NotFound("project not found")
        return p

    async def update_rules(self, ctx: OrgContext, project_id: str, rules: list[str]) -> Project:
        async with self._db.session() as s, s.begin():
            p = await s.scalar(select(Project).where(Project.id == project_id, Project.org_id == ctx.org_id))
            if p is None:
                raise NotFound("project not found")
            p.rules = self._clean_rules(rules)
            audit.record(s, "project.rules_updated", org_id=ctx.org_id, actor_user_id=ctx.user_id,
                         target_type="project", target_id=p.id, details={"count": len(p.rules)})
        return p
