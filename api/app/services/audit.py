"""Audit log. Entries are added to the caller's session, so they commit (or roll back)
atomically with the business change they describe."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditEvent


def record(
    session: AsyncSession,
    action: str,
    *,
    org_id: str | None,
    actor_user_id: str | None,
    target_type: str | None = None,
    target_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    ev = AuditEvent(org_id=org_id, actor_user_id=actor_user_id, action=action,
                    target_type=target_type, target_id=target_id, details=details or {})
    session.add(ev)
    return ev


async def list_for_org(session: AsyncSession, org_id: str, limit: int = 100) -> list[AuditEvent]:
    rows = await session.scalars(
        select(AuditEvent).where(AuditEvent.org_id == org_id)
        .order_by(AuditEvent.created_at.desc()).limit(limit)
    )
    return list(rows)
