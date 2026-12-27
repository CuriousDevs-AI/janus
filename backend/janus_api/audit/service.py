from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session
from sqlalchemy.sql import text

from janus_api.audit.models import AuditLog, DetailValue

# The detail that names the customer on a row their own action wrote (`as_customer`).
BY_CUSTOMER = "by_customer"


def record(
    db: AsyncSession,
    action: str,
    *,
    user_id: int | None = None,
    tenant_id: int | None = None,
    ip: str | None = None,
    details: Mapping[str, DetailValue] | None = None,
) -> None:
    db.add(
        AuditLog(
            action=action,
            user_id=user_id,
            tenant_id=tenant_id,
            ip=ip,
            details=dict(details or {}),
        )
    )


def as_customer(db: AsyncSession, name: str) -> None:
    """Every audit row this request writes from here is the customer's own action on a public
    link (accepting or signing a quote): no person of the company did it, so the row has no
    user, like the link's other rows, and names the customer instead. The rules that move the
    deal still run for its owner; only the trail says who acted. The request must not set a
    person in the database context (`set_context(user_id=...)`), or the rows are refused."""

    def before_flush(session: Session, _context: Any, _instances: Any) -> None:
        for obj in session.new:
            if isinstance(obj, AuditLog) and BY_CUSTOMER not in (obj.details or {}):
                obj.user_id = None
                obj.details = {**(obj.details or {}), BY_CUSTOMER: name}

    event.listen(db.sync_session, "before_flush", before_flush)


def customer_named(details: dict[str, Any] | None) -> str | None:
    """Who a customer's own row names ("Customer: Ravi Kumar"); None for anyone else's row."""
    if BY_CUSTOMER not in (details or {}):
        return None
    name = str((details or {})[BY_CUSTOMER] or "").strip()
    return f"Customer: {name}" if name else "Customer"


async def record_coalesced(
    db: AsyncSession,
    action: str,
    *,
    user_id: int,
    tenant_id: int,
    ip: str | None,
    details: Mapping[str, DetailValue],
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
