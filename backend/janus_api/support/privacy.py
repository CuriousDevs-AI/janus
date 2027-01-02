"""A customer's support tickets under a privacy request (privacy/service: export and erase).

A ticket is the customer's when it was opened for them (`contact_id`), or, unlinked, when its
customer text is exactly one of their names, emails or phones in the same company, the phone typed
any way: tickets opened before the link (0573) whose text fit more than one customer stay
unlinked, and erasing either of them clears it, so no copy of the name outlives the erasure.
Erasure blanks the customer and what they wrote (the description); the subject and resolution keep
the issue with the person's names, emails and phones taken out, as do its notes and history;
what was written to them goes. Number, status, priority and dates
stay, and an unlinked ticket is linked to the erased record, so a copy of it is known for theirs.
"""

from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.person import ERASED, PHONE_TEXT, Person
from janus_api.support.models import SupportTicket, SupportTicketEntry


def _theirs(tenant_id: int, person: Person) -> ColumnElement[bool]:
    customer = func.lower(func.btrim(SupportTicket.customer))
    return and_(
        SupportTicket.tenant_id == tenant_id,
        or_(
            SupportTicket.contact_id.in_(person.ids),
            and_(
                SupportTicket.contact_id.is_(None),
                or_(
                    customer.in_(person.said),
                    and_(
                        customer.regexp_match(f"^{PHONE_TEXT}$"),
                        func.regexp_replace(customer, "[^0-9]", "", "g").in_(person.dialled),
                    ),
                ),
            ),
        ),
    )


async def count_of(db: AsyncSession, tenant_id: int, person: Person) -> int:
    found = await db.scalar(select(func.count(SupportTicket.id)).where(_theirs(tenant_id, person)))
    return int(found or 0)


async def keys_of(db: AsyncSession, tenant_id: int, person: Person) -> set[str]:
    """The screens' ids of their tickets."""
    rows = await db.scalars(select(SupportTicket.external_key).where(_theirs(tenant_id, person)))
    return set(rows.all())


async def export_rows(db: AsyncSession, tenant_id: int, person: Person) -> list[dict[str, Any]]:
    rows = await db.scalars(
        select(SupportTicket).where(_theirs(tenant_id, person)).order_by(SupportTicket.id)
    )
    tickets = rows.all()
    said: dict[int, list[dict[str, Any]]] = {}
    for entry in await _entries(db, tenant_id, [t.id for t in tickets]):
        if entry.kind != "event":
            said.setdefault(entry.ticket_id, []).append(
                {
                    "kind": entry.kind,
                    "via": entry.via,
                    "text": entry.body,
                    "at": entry.created_at.isoformat(),
                }
            )
    return [
        {
            "number": t.number,
            "subject": t.subject,
            "description": t.description,
            "customer": t.customer,
            "priority": t.priority,
            "status": t.status,
            "resolution": t.resolution,
            "raised_on": t.raised_on.isoformat(),
            "notes_and_replies": said.get(t.id, []),
        }
        for t in tickets
    ]


async def _entries(
    db: AsyncSession, tenant_id: int, ticket_ids: list[int]
) -> list[SupportTicketEntry]:
    if not ticket_ids:
        return []
    rows = await db.scalars(
        select(SupportTicketEntry)
        .where(
            SupportTicketEntry.tenant_id == tenant_id, SupportTicketEntry.ticket_id.in_(ticket_ids)
        )
        .order_by(SupportTicketEntry.id)
    )
    return list(rows.all())


async def erase_customer(db: AsyncSession, tenant_id: int, person: Person) -> set[str]:
    """Takes the person (as they were before the erasure) out of their tickets. Returns the
    screens' ids of those tickets, whose copies are cleared too (state/privacy.py)."""
    rows = (
        await db.scalars(select(SupportTicket).where(_theirs(tenant_id, person)).with_for_update())
    ).all()
    customer = {t.id: t.customer for t in rows}
    for entry in await _entries(db, tenant_id, list(customer)):
        entry.body = (
            ERASED if entry.kind == "reply" else person.scrub(entry.body, customer[entry.ticket_id])
        )
    for t in rows:
        t.subject = person.scrub(t.subject, t.customer)[:200]
        t.resolution = person.scrub(t.resolution, t.customer)[:300] if t.resolution else None
        # Marked, not emptied: a screen fills a missing description from its own copy.
        t.description = ERASED
        t.customer = None
        t.contact_id = t.contact_id or person.id
    return {t.external_key for t in rows}
