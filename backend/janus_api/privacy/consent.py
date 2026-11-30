"""The consent log (DPDP Act 2023, s.6): who agreed to what, where, when, under which notice, and
who took it back.

Each purpose has its own consent: marketing email, WhatsApp, calls, SMS and call recording (in-app
browser calls). A row is never edited; the latest row for a person and purpose is where it stands
now. A person with no row for a purpose has not been asked through Janus, which is not a
withdrawal: sends keep their own rules (opt-in flags, suppression list, STOP) for them. A
withdrawal, though, always stops the sends that need that consent (see `withdrawn`), whatever the
older flags say.

The contact's opt-in flags (email_opt_in, whatsapp_opt_in) follow the log, so every screen and
send that already reads them agrees with it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.security import now
from janus_api.crm.models import Contact
from janus_api.privacy.models import ConsentEvent, PrivacySettings

PURPOSES: dict[str, str] = {
    "marketing_email": "Marketing email",
    "whatsapp": "WhatsApp messages",
    "calls": "Phone calls",
    "sms": "SMS",
    # Recording an in-app browser call (asked on the call page each time; migration 0450).
    "call_recording": "Call recording",
}
SOURCES: dict[str, str] = {
    "web_form": "Website form",
    "whatsapp": "WhatsApp opt-in or STOP",
    "import": "Import",
    "booking_page": "Booking page",
    "manual": "Recorded by the team",
    "email_unsubscribe": "Email unsubscribe link",
    "privacy_request": "Privacy request",
    "lead_source": "Lead source",
    "browser_call": "In-app call page",
}
ACTIONS = ("granted", "withdrawn")
# What the contact's own flags hold for a purpose.
FLAGS = {"marketing_email": "email_opt_in", "whatsapp": "whatsapp_opt_in"}

# Form and import fields that carry a tick for a purpose. Only an explicit yes counts.
PAYLOAD_KEYS: dict[str, tuple[str, ...]] = {
    "marketing_email": (
        "email_consent",
        "email_opt_in",
        "marketing_consent",
        "marketing_email_consent",
        "consent_email",
    ),
    "whatsapp": ("whatsapp_consent", "whatsapp_opt_in", "consent_whatsapp"),
    "calls": ("call_consent", "calls_consent", "consent_calls"),
    "sms": ("sms_consent", "sms_opt_in", "consent_sms"),
}
YES = {"yes", "y", "true", "1", "on", "agree", "agreed", "i agree", "haan", "ha", "checked"}


def is_yes(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value == 1
    return isinstance(value, str) and " ".join(value.casefold().split()) in YES


def purposes_in(payload: Mapping[str, Any]) -> list[str]:
    """The purposes a form submission or import row explicitly agreed to."""
    keys = {
        str(k).strip().casefold().replace(" ", "_").replace("-", "_"): v for k, v in payload.items()
    }
    found = [p for p, names in PAYLOAD_KEYS.items() if any(is_yes(keys.get(n)) for n in names)]
    # A single "consent" tick on a form covers what the form collects: email and WhatsApp.
    if is_yes(keys.get("consent")):
        found += [p for p in ("marketing_email", "whatsapp") if p not in found]
    return found


async def notice_version(db: AsyncSession, tenant_id: int) -> str:
    version = await db.scalar(
        select(PrivacySettings.notice_version).where(PrivacySettings.tenant_id == tenant_id)
    )
    return version or "v1"


async def record_consent(
    db: AsyncSession,
    contact: Contact,
    purpose: str,
    action: str,
    source: str,
    *,
    user_id: int | None = None,
    note: str = "",
    version: str | None = None,
    stop_sequences: bool = True,
) -> ConsentEvent:
    """Adds one row to the log and brings the contact's flags in line. A withdrawal of marketing
    email or WhatsApp also stops the person's running sequences."""
    if purpose not in PURPOSES or action not in ACTIONS or source not in SOURCES:
        raise ValueError(f"bad consent event {purpose}/{action}/{source}")
    event = ConsentEvent(
        tenant_id=contact.tenant_id,
        contact_id=contact.id,
        purpose=purpose,
        action=action,
        source=source,
        notice_version=(
            version if version is not None else await notice_version(db, contact.tenant_id)
        )[:40],
        note=note[:300],
        recorded_by=user_id,
    )
    db.add(event)
    flag = FLAGS.get(purpose)
    if flag:
        setattr(contact, flag, action == "granted")
    contact.consent_source = SOURCES[source][:80]
    contact.consent_updated_at = now()
    await db.flush()
    if action == "withdrawn" and stop_sequences and purpose in ("marketing_email", "whatsapp"):
        from janus_api.crm.sequences import stop_for_contact

        await stop_for_contact(db, contact.tenant_id, contact.id, "unsubscribed")
    return event


async def record_many(
    db: AsyncSession,
    contact: Contact,
    purposes: Iterable[str],
    action: str,
    source: str,
    **kwargs: Any,
) -> int:
    """Records the purposes whose state changes; a purpose already in that state is left be."""
    current = await state(db, contact.tenant_id, contact.id)
    count = 0
    for purpose in purposes:
        if current.get(purpose, {}).get("action") == action:
            continue
        await record_consent(db, contact, purpose, action, source, **kwargs)
        count += 1
    return count


async def state(db: AsyncSession, tenant_id: int, contact_id: int) -> dict[str, dict[str, Any]]:
    """Where each purpose stands for one person: the latest event, or nothing."""
    rows = (
        await db.scalars(
            select(ConsentEvent)
            .where(ConsentEvent.tenant_id == tenant_id, ConsentEvent.contact_id == contact_id)
            .order_by(ConsentEvent.purpose, ConsentEvent.id.desc())
            .distinct(ConsentEvent.purpose)
        )
    ).all()
    return {r.purpose: _event_out(r) for r in rows}


async def withdrawn_for(
    db: AsyncSession, tenant_id: int, contact_ids: Iterable[int], purpose: str
) -> set[int]:
    """Of these people, those whose latest word on this purpose is a withdrawal."""
    ids = list({int(i) for i in contact_ids})
    if not ids:
        return set()
    rows = (
        await db.execute(
            select(ConsentEvent.contact_id, ConsentEvent.action)
            .where(
                ConsentEvent.tenant_id == tenant_id,
                ConsentEvent.contact_id.in_(ids),
                ConsentEvent.purpose == purpose,
            )
            .order_by(ConsentEvent.contact_id, ConsentEvent.id.desc())
            .distinct(ConsentEvent.contact_id)
        )
    ).all()
    return {int(c) for c, action in rows if action == "withdrawn"}


async def withdrawn(db: AsyncSession, tenant_id: int, contact_id: int, purpose: str) -> bool:
    """Whether this person has withdrawn consent for this purpose: the check every send that needs
    consent makes before it goes."""
    return contact_id in await withdrawn_for(db, tenant_id, [contact_id], purpose)


async def history(db: AsyncSession, tenant_id: int, contact_id: int) -> list[dict[str, Any]]:
    rows = (
        await db.scalars(
            select(ConsentEvent)
            .where(ConsentEvent.tenant_id == tenant_id, ConsentEvent.contact_id == contact_id)
            .order_by(ConsentEvent.id.desc())
        )
    ).all()
    return [_event_out(r) for r in rows]


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _event_out(r: ConsentEvent) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "purpose": r.purpose,
        "purposeLabel": PURPOSES.get(r.purpose, r.purpose),
        "action": r.action,
        "source": r.source,
        "sourceLabel": SOURCES.get(r.source, r.source),
        "noticeVersion": r.notice_version,
        "note": r.note,
        "recordedBy": str(r.recorded_by) if r.recorded_by else None,
        "at": _iso(r.created_at),
    }
