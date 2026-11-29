from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import text

from janus_api.audit.models import AuditLog


def record(
    db: AsyncSession,
    action: str,
    *,
    user_id: int | None = None,
    tenant_id: int | None = None,
    ip: str | None = None,
    details: dict[str, str | int | bool] | None = None,
) -> None:
    db.add(
        AuditLog(action=action, user_id=user_id, tenant_id=tenant_id, ip=ip, details=details or {})
    )


async def record_coalesced(
    db: AsyncSession,
    action: str,
    *,
    user_id: int,
    tenant_id: int,
    ip: str | None,
    details: dict[str, str | int | bool],
    same: tuple[str, ...],
    minutes: int = 10,
) -> None:
    """Records a save that screens repeat as someone works, once per stretch of work. A save by the
    same person, of the same record (the `same` detail keys), within `minutes` of their last one is
    already told by that row, so nothing more is added."""
    since = datetime.now(UTC) - timedelta(minutes=minutes)
    query = select(AuditLog.id).where(
        AuditLog.tenant_id == tenant_id,
        AuditLog.user_id == user_id,
        AuditLog.action == action,
        AuditLog.created_at >= since,
    )
    for key in same:
        query = query.where(AuditLog.details[key].astext == str(details.get(key, "")))
    if await db.scalar(query.limit(1)) is not None:
        return
    record(db, action, user_id=user_id, tenant_id=tenant_id, ip=ip, details=details)


async def purge_expired(factory: async_sessionmaker[AsyncSession]) -> int:
    """The worker's daily pass: removes every company's events older than it keeps them."""
    async with factory() as db, db.begin():
        return int(await db.scalar(text("SELECT public.purge_old_audit_logs()")) or 0)
