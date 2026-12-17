"""A customer's support tickets under a privacy request (privacy/service: export and erase).

A ticket is the customer's when it was opened for them (`contact_id`), or, unlinked, when its
customer text is exactly their name, email or phone in the same company: tickets opened before the
link (0573) whose text fit more than one customer stay unlinked, and erasing either of them clears
it, so no copy of the name outlives the erasure. Erasure blanks the customer and what they wrote
(the description); the subject and resolution keep the issue with the person's name, email and
phone taken out. Number, status, priority and dates stay.
"""

import re
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.crm.models import Contact
from janus_api.support.models import SupportTicket

ERASED = "[erased]"


def _said(*values: str | None) -> list[str]:
    """The texts a ticket's customer field could hold for a person, as compared."""
    return [v.strip().lower() for v in values if v and v.strip()]


def _theirs(tenant_id: int, contact_id: int, said: list[str]) -> ColumnElement[bool]:
    customer = func.lower(func.btrim(SupportTicket.customer))
    return and_(
        SupportTicket.tenant_id == tenant_id,
        or_(
            SupportTicket.contact_id == contact_id,
            SupportTicket.contact_id.is_(None) & customer.in_(said or [""]),
        ),
    )


async def customer_named(db: AsyncSession, tenant_id: int, customer: str) -> int | None:
    """The one current customer whose name, email or phone is exactly `customer`, if only one is
    (the rule migration 0573 linked tickets on file by)."""
    said = customer.strip().lower()
    if not said:
        return None
    ids = (
        await db.scalars(
            select(Contact.id)
            .where(
                Contact.tenant_id == tenant_id,
                Contact.erased_at.is_(None),
                Contact.archived_at.is_(None),
                or_(
                    func.lower(func.btrim(Contact.name)) == said,
                    func.lower(Contact.email) == said,
                    Contact.phone_e164 == customer.strip(),
                ),
            )
            .limit(2)
        )
    ).all()
    return ids[0] if len(ids) == 1 else None


async def count_of(db: AsyncSession, tenant_id: int, contact: Contact) -> int:
    said = _said(contact.name, contact.email, contact.phone_e164)
    found = await db.scalar(
        select(func.count(SupportTicket.id)).where(_theirs(tenant_id, contact.id, said))
    )
    return int(found or 0)


async def export_rows(db: AsyncSession, tenant_id: int, contact: Contact) -> list[dict[str, Any]]:
    said = _said(contact.name, contact.email, contact.phone_e164)
    rows = await db.scalars(
        select(SupportTicket).where(_theirs(tenant_id, contact.id, said)).order_by(SupportTicket.id)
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
        }
        for t in rows.all()
    ]


def _person(name: str, email: str, phone: str) -> re.Pattern[str] | None:
    """Matches the person's name (whole, or any word of it of 3+ letters), email and phone
    (with or without +91, spaced or not)."""
    parts = [re.escape(name.strip())] if name.strip() else []
    parts += [re.escape(w) for w in name.split() if len(w) >= 3]
    if email:
        parts.append(re.escape(email))
    digits = re.sub(r"\D", "", phone)[-10:]
    if digits:
        parts.append(r"(?:\+?91[\s-]?)?" + r"[\s-]?".join(digits))
    if not parts:
        return None
    parts.sort(key=len, reverse=True)
    return re.compile(rf"(?<!\w)(?:{'|'.join(parts)})(?!\w)", re.IGNORECASE)


async def erase_customer(
    db: AsyncSession, tenant_id: int, contact_id: int, name: str, email: str, phone: str
) -> None:
    """Takes the person out of their tickets (`name`, `email`, `phone`: as they were before the
    erasure)."""
    person = _person(name, email, phone)

    def scrub(text: str | None, limit: int) -> str | None:
        return person.sub(ERASED, text)[:limit] if person and text else text

    rows = await db.scalars(
        select(SupportTicket)
        .where(_theirs(tenant_id, contact_id, _said(name, email, phone)))
        .with_for_update()
    )
    for t in rows.all():
        t.customer = None
        t.description = None
        t.subject = scrub(t.subject, 200) or ERASED
        t.resolution = scrub(t.resolution, 300)
