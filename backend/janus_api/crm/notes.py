"""Notes on leads, deals and customers: one store, shown on every record a note concerns.

A note is a crm_activities row of kind 'note' (migration 0183) carrying the lead, the deal and the
customer it is about. Reading follows the records, not the columns written at the time, so a note
written on a lead before its deal existed still shows on the deal:

- a lead shows its own notes, its deal's notes and notes on its customer as a whole;
- a deal shows the same as its lead;
- a customer shows its own notes and the notes on every lead (and deal) of theirs the reader may
  see.

Who may read is decided by the record (the caller checks it); every note on a record the person
may see is shown, whoever wrote it.
"""

from datetime import date
from typing import Literal

from sqlalchemy import and_, false, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from janus_api.auth.models import User
from janus_api.core.security import now
from janus_api.crm.models import Activity, Deal

About = Literal["lead", "deal", "customer"]
# One page of notes, newest first; older pages follow with after_id.
PAGE = 50


def about(a: Activity) -> About:
    """What a note was written on: a deal, a lead, or the customer as a whole."""
    if a.deal_id is not None:
        return "deal"
    if a.lead_id is not None:
        return "lead"
    return "customer"


def concerning(
    *,
    lead_ids: list[int] | None = None,
    deal_ids: list[int] | None = None,
    contact_ids: list[int] | None = None,
    customer_of: list[int] | None = None,
) -> ColumnElement[bool]:
    """Notes on any of these leads, deals or customers; customer_of adds notes written on the
    customer as a whole (no lead, no deal)."""
    parts: list[ColumnElement[bool]] = []
    if lead_ids:
        parts.append(Activity.lead_id.in_(lead_ids))
    if deal_ids:
        parts.append(Activity.deal_id.in_(deal_ids))
    if contact_ids:
        parts.append(Activity.contact_id.in_(contact_ids))
    if customer_of:
        parts.append(
            and_(
                Activity.contact_id.in_(customer_of),
                Activity.lead_id.is_(None),
                Activity.deal_id.is_(None),
            )
        )
    return or_(*parts) if parts else false()


async def read(
    db: AsyncSession,
    tenant_id: int,
    condition: ColumnElement[bool],
    *,
    after_id: int = 0,
    limit: int = PAGE,
) -> list[tuple[Activity, str | None]]:
    """Newest first, with each author's name; after_id pages past an earlier page's last note."""
    q = (
        select(Activity, User.name)
        .outerjoin(User, User.id == Activity.created_by)
        .where(
            Activity.tenant_id == tenant_id,
            Activity.kind == "note",
            Activity.deleted_at.is_(None),
            condition,
        )
        .order_by(Activity.created_at.desc(), Activity.id.desc())
        .limit(limit)
    )
    if after_id:
        anchor = await db.get(Activity, after_id)
        if anchor is not None and anchor.tenant_id == tenant_id:
            q = q.where(
                or_(
                    Activity.created_at < anchor.created_at,
                    and_(Activity.created_at == anchor.created_at, Activity.id < anchor.id),
                )
            )
        else:
            q = q.where(Activity.id < after_id)
    return [(a, name) for a, name in (await db.execute(q)).all()]


async def deal_of_lead(db: AsyncSession, tenant_id: int, lead_id: int) -> int | None:
    deal_id: int | None = await db.scalar(
        select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead_id)
    )
    return deal_id


def follow_up_day(a: Activity) -> date | None:
    return a.follow_up_on


async def write(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    *,
    body: str,
    contact_id: int,
    lead_id: int | None = None,
    deal_id: int | None = None,
    crm_id: int | None = None,
    follow_up_on: date | None = None,
    subject: str = "Note",
) -> Activity:
    """Writes a note down; a note records something that happened, so it is logged done."""
    ts = now()
    note = Activity(
        tenant_id=tenant_id,
        kind="note",
        subject=subject,
        description=body,
        lead_id=lead_id,
        deal_id=deal_id,
        contact_id=contact_id,
        owner_id=user_id,
        assigned_to=user_id,
        created_by=user_id,
        completed_by=user_id,
        completed_at=ts,
        follow_up_on=follow_up_on,
        outcome="follow_up" if follow_up_on else None,
        source="manual",
        crm_id=crm_id,
    )
    db.add(note)
    await db.flush()
    await db.refresh(note)
    return note
