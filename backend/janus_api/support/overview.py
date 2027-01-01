"""What Customer Support tells other modules about one company: its open tickets.

Other modules read Support through these functions, never its tables. Each runs under the
company's own context (the caller sets it), so row-level security applies.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from janus_api.support.models import SupportTicket

CLOSED = ("resolved", "closed")


@dataclass(frozen=True)
class Tickets:
    open: int
    urgent: int
    escalated: int
    older_than_week: int


async def open_count(db: AsyncSession, tenant_id: int) -> int:
    """Tickets not yet resolved or closed."""
    count = await db.scalar(
        select(func.count(SupportTicket.id)).where(
            SupportTicket.tenant_id == tenant_id, SupportTicket.status.not_in(CLOSED)
        )
    )
    return int(count or 0)


async def customers_of(db: AsyncSession, tenant_id: int, keys: set[str]) -> dict[str, int]:
    """The customer each of these tickets (by the screens' ids) was opened for, where it has one."""
    if not keys:
        return {}
    rows = await db.execute(
        select(SupportTicket.external_key, SupportTicket.contact_id).where(
            SupportTicket.tenant_id == tenant_id,
            SupportTicket.external_key.in_(keys),
            SupportTicket.contact_id.is_not(None),
        )
    )
    return {key: int(contact_id) for key, contact_id in rows}


async def tickets(db: AsyncSession, tenant_id: int, today: date) -> Tickets:
    """Open tickets, and how many of them are urgent, escalated or more than a week old."""
    open_ = and_(SupportTicket.tenant_id == tenant_id, SupportTicket.status.not_in(CLOSED))
    count = func.count(SupportTicket.id)
    total, urgent, escalated, old = (
        await db.execute(
            select(
                count,
                count.filter(SupportTicket.priority.in_(("urgent", "high"))),
                count.filter(SupportTicket.status == "escalated"),
                count.filter(SupportTicket.raised_on <= today - timedelta(days=7)),
            ).where(open_)
        )
    ).one()
    return Tickets(
        open=int(total or 0),
        urgent=int(urgent or 0),
        escalated=int(escalated or 0),
        older_than_week=int(old or 0),
    )


def _theirs(tenant_id: int, user_id: int) -> list[ColumnElement[bool]]:
    return [
        SupportTicket.tenant_id == tenant_id,
        SupportTicket.assignee == str(user_id),
        SupportTicket.status.not_in(CLOSED),
    ]


async def assigned_count(db: AsyncSession, tenant_id: int, user_id: int) -> int:
    """Open tickets this person is answering."""
    count = await db.scalar(
        select(func.count(SupportTicket.id)).where(*_theirs(tenant_id, user_id))
    )
    return int(count or 0)


async def hand_over(db: AsyncSession, tenant_id: int, leaver: int, taker: int) -> None:
    """Their open tickets go to someone else, when they leave."""
    await db.execute(
        update(SupportTicket).where(*_theirs(tenant_id, leaver)).values(assignee=str(taker))
    )
