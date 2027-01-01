"""Business → Privacy & DPDP: the company's privacy settings, data principal requests, the export
of everything held about one person, and erasure.

DPDP Act 2023 gives the people in a company's CRM (its data principals) the right to access a
summary of their data (s.11), to correct and erase it (s.12), to grievance redressal (s.13) and to
nominate someone (s.14). Each request is logged with who asked, how they were verified, when it is
due (30 days unless the company sets otherwise), its status, who handles it and notes.

Erasure anonymises the person across CRM tables in one transaction; GST tax invoices stay as they
are (the CGST Act, s.36, keeps them for 72 months) and are listed as retained by law. It is always
previewed first and needs the admin to type ERASE.
"""

from __future__ import annotations

import secrets
from datetime import date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import (
    ColumnElement,
    Select,
    Text,
    any_,
    bindparam,
    delete,
    func,
    or_,
    select,
    union,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError, ProcessingError
from janus_api.core.person import ERASED, Person
from janus_api.core.security import now
from janus_api.crm.models import (
    Activity,
    Contact,
    ContactEntry,
    CustomerNote,
    CustomFieldVal,
    Deal,
    Lead,
    LeadNote,
)
from janus_api.privacy import consent as consent_log
from janus_api.privacy.models import PrivacyRequest, PrivacySettings
from janus_api.projects import privacy as projects_privacy
from janus_api.state import privacy as state_privacy
from janus_api.support import privacy as support_privacy

KINDS = {
    "access": "Access my data",
    "correction": "Correct my data",
    "erasure": "Erase my data",
    "grievance": "Grievance",
    "nominee": "Nominate someone",
}
STATUSES = {
    "awaiting_verification": "Waiting for email verification",
    "open": "Open",
    "in_progress": "In progress",
    "completed": "Completed",
    "rejected": "Rejected",
}
OPEN = ("open", "in_progress")
CLOSED = ("completed", "rejected")
# CGST Act s.36 and rule 56: tax invoices are kept for 72 months.
INVOICE_REASON = "GST tax invoice: the CGST Act (s.36) requires it to be kept for 72 months."


def today() -> date:
    return (now() + timedelta(hours=5, minutes=30)).date()


def public_url(key: str) -> str:
    return f"{get_settings().frontend_url.rstrip('/')}/privacy/{key}"


# ── Settings ─────────────────────────────────────────────────────────────────────────────────


class SettingsIn(BaseModel):
    grievanceName: str | None = Field(default=None, max_length=160)
    grievanceEmail: EmailStr | None = None
    retentionNote: str | None = Field(default=None, max_length=2000)
    dueDays: int | None = Field(default=None, ge=1, le=90)
    noticeVersion: str | None = Field(default=None, min_length=1, max_length=40)
    publicEnabled: bool | None = None
    newLink: bool = False


async def settings_row(db: AsyncSession, tenant_id: int) -> PrivacySettings:
    row = await db.get(PrivacySettings, tenant_id)
    if row is None:
        row = PrivacySettings(tenant_id=tenant_id, public_key=secrets.token_urlsafe(18))
        db.add(row)
        await db.flush()
        await db.refresh(row)
    return row


def settings_out(row: PrivacySettings) -> dict[str, Any]:
    return {
        "grievanceName": row.grievance_name,
        "grievanceEmail": row.grievance_email,
        "retentionNote": row.retention_note,
        "dueDays": row.due_days,
        "noticeVersion": row.notice_version,
        "publicEnabled": row.public_enabled,
        "publicUrl": public_url(row.public_key),
        # The public form names the Grievance Officer; it cannot be switched on without one.
        "ready": bool(row.grievance_name.strip() and row.grievance_email.strip()),
    }


async def update_settings(
    db: AsyncSession, tenant_id: int, user_id: int, data: SettingsIn, ip: str | None
) -> dict[str, Any]:
    row = await settings_row(db, tenant_id)
    changed: list[str] = []

    def put(attr: str, value: object) -> None:
        if value is not None and getattr(row, attr) != value:
            setattr(row, attr, value)
            changed.append(attr)

    put("grievance_name", data.grievanceName.strip() if data.grievanceName is not None else None)
    put("grievance_email", str(data.grievanceEmail).lower() if data.grievanceEmail else None)
    put("retention_note", data.retentionNote.strip() if data.retentionNote is not None else None)
    put("due_days", data.dueDays)
    put("notice_version", data.noticeVersion.strip() if data.noticeVersion else None)
    put("public_enabled", data.publicEnabled)
    if data.newLink:
        row.public_key = secrets.token_urlsafe(18)
        changed.append("public_key")
    if row.public_enabled and not (row.grievance_name.strip() and row.grievance_email.strip()):
        raise ApiError(
            "grievance_officer_required",
            "Add the Grievance Officer's name and email before switching the public form on: "
            "the form shows them.",
            422,
        )
    if changed:
        row.updated_by, row.updated_at = user_id, now()
        record(
            db,
            "privacy.settings_updated",
            user_id=user_id,
            tenant_id=tenant_id,
            ip=ip,
            details={"fields": ",".join(changed)},
        )
    await db.flush()
    return settings_out(row)


# ── Requests ─────────────────────────────────────────────────────────────────────────────────


class RequestIn(BaseModel):
    kind: str = Field(pattern=r"^(access|correction|erasure|grievance|nominee)$")
    requesterName: str = Field(min_length=1, max_length=160)
    requesterEmail: EmailStr | None = None
    requesterPhone: str = Field(default="", max_length=20)
    details: str = Field(default="", max_length=4000)
    contactId: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    # Why the customer is the person asking although their email and phone differ (see _link).
    linkReason: str | None = Field(default=None, max_length=500)
    verified: bool = False
    assigneeId: str | None = Field(default=None, pattern=r"^\d{1,18}$")


class RequestPatch(BaseModel):
    status: str | None = Field(default=None, pattern=r"^(open|in_progress|completed|rejected)$")
    assigneeId: str | None = Field(default=None, pattern=r"^(\d{1,18}|none)$")
    contactId: str | None = Field(default=None, pattern=r"^(\d{1,18}|none)$")
    linkReason: str | None = Field(default=None, max_length=500)
    verified: bool | None = None
    dueOn: date | None = None
    resolution: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=2000)


async def _names(db: AsyncSession, ids: set[int | None]) -> dict[int, str]:
    wanted = [i for i in ids if i]
    if not wanted:
        return {}
    rows = (await db.execute(select(User.id, User.name).where(User.id.in_(wanted)))).all()
    return {int(i): n for i, n in rows}


async def _people(db: AsyncSession, tenant_id: int, ids: set[int | None]) -> dict[int, Contact]:
    wanted = [i for i in ids if i]
    if not wanted:
        return {}
    rows = (
        await db.scalars(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.id.in_(wanted))
        )
    ).all()
    return {c.id: c for c in rows}


def _person(c: Contact | None) -> dict[str, Any] | None:
    if c is None:
        return None
    return {
        "id": str(c.id),
        "name": c.name,
        "email": c.email,
        "phone": c.phone_e164,
        "erased": c.erased_at is not None,
    }


def request_out(
    r: PrivacyRequest, names: dict[int, str], people: dict[int, Contact]
) -> dict[str, Any]:
    overdue = r.status in OPEN and r.due_on is not None and r.due_on < today()
    return {
        "id": str(r.id),
        "reference": f"DPR-{r.id:05d}",
        "kind": r.kind,
        "kindLabel": KINDS[r.kind],
        "status": r.status,
        "statusLabel": STATUSES[r.status],
        "channel": r.channel,
        "requesterName": r.requester_name,
        "requesterEmail": r.requester_email,
        "requesterPhone": r.requester_phone,
        "details": r.details,
        "verification": r.verification,
        "verifiedAt": r.verified_at,
        "dueOn": r.due_on,
        "overdue": overdue,
        "assigneeId": str(r.assignee_id) if r.assignee_id else None,
        "assigneeName": names.get(r.assignee_id or 0),
        "person": _person(people.get(r.contact_id or 0)),
        "notes": r.notes or [],
        "resolution": r.resolution,
        "erasure": r.erasure,
        "createdAt": r.created_at,
        "closedAt": r.closed_at,
    }


async def _out_one(db: AsyncSession, r: PrivacyRequest) -> dict[str, Any]:
    names = await _names(db, {r.assignee_id})
    # Not linked: the customer with the phone they typed is offered, never linked by itself.
    suggested = (
        await phone_match(db, r.tenant_id, r.requester_phone)
        if r.contact_id is None and r.requester_phone
        else None
    )
    people = await _people(db, r.tenant_id, {r.contact_id, suggested})
    return {**request_out(r, names, people), "suggestion": _person(people.get(suggested or 0))}


async def list_requests(
    db: AsyncSession, tenant_id: int, view: str = "active"
) -> list[dict[str, Any]]:
    query = select(PrivacyRequest).where(PrivacyRequest.tenant_id == tenant_id)
    if view == "active":
        query = query.where(PrivacyRequest.status.in_(OPEN))
    elif view == "unverified":
        query = query.where(PrivacyRequest.status == "awaiting_verification")
    elif view == "closed":
        query = query.where(PrivacyRequest.status.in_(CLOSED))
    rows = (
        await db.scalars(
            query.order_by(
                PrivacyRequest.due_on.asc().nulls_last(), PrivacyRequest.id.desc()
            ).limit(500)
        )
    ).all()
    names = await _names(db, {r.assignee_id for r in rows})
    people = await _people(db, tenant_id, {r.contact_id for r in rows})
    return [request_out(r, names, people) for r in rows]


async def summary(db: AsyncSession, tenant_id: int) -> dict[str, int]:
    open_, overdue, unverified, due_soon = (
        await db.execute(
            select(
                func.count().filter(PrivacyRequest.status.in_(OPEN)),
                func.count().filter(
                    PrivacyRequest.status.in_(OPEN), PrivacyRequest.due_on < today()
                ),
                func.count().filter(PrivacyRequest.status == "awaiting_verification"),
                func.count().filter(
                    PrivacyRequest.status.in_(OPEN),
                    PrivacyRequest.due_on >= today(),
                    PrivacyRequest.due_on <= today() + timedelta(days=7),
                ),
            ).where(PrivacyRequest.tenant_id == tenant_id)
        )
    ).one()
    return {
        "open": int(open_),
        "overdue": int(overdue),
        "awaitingVerification": int(unverified),
        "dueThisWeek": int(due_soon),
    }


async def _member(db: AsyncSession, tenant_id: int, user_id: int) -> None:
    from janus_api.org.models import Membership

    found = await db.scalar(
        select(Membership.id).where(
            Membership.tenant_id == tenant_id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    )
    if found is None:
        raise ApiError("invalid_assignee", "Choose an active member of this company.", 422)


async def _contact(db: AsyncSession, tenant_id: int, contact_id: int) -> Contact:
    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
    )
    if contact is None:
        raise ApiError("not_found", "That customer was not found.", 404)
    return contact


def _note(r: PrivacyRequest, by: int | None, by_name: str, text: str, kind: str = "note") -> None:
    r.notes = [
        *(r.notes or []),
        {
            "at": now().isoformat(),
            "by": str(by) if by else None,
            "byName": by_name,
            "kind": kind,
            "text": text[:2000],
        },
    ]


async def _only_one(db: AsyncSession, tenant_id: int, column: Any, value: str) -> int | None:
    ids = (
        await db.scalars(
            select(Contact.id)
            .where(Contact.tenant_id == tenant_id, column == value, Contact.erased_at.is_(None))
            .limit(2)
        )
    ).all()
    return int(ids[0]) if len(ids) == 1 else None


async def match_person(db: AsyncSession, tenant_id: int, email: str) -> int | None:
    """The one CRM person with this email, if exactly one. Only the email links a request by
    itself: it is what the requester proved they hold; a phone number they typed proves nothing."""
    email = email.strip().lower()
    return await _only_one(db, tenant_id, func.lower(Contact.email), email) if email else None


async def phone_match(db: AsyncSession, tenant_id: int, phone: str) -> int | None:
    """The one CRM person with this phone, offered to the team as a possible match only."""
    from janus_api.crm.service import normalize_phone

    try:
        e164 = normalize_phone(phone)
    except ProcessingError:
        return None
    return await _only_one(db, tenant_id, Contact.phone_e164, e164) if e164 else None


async def _link(
    db: AsyncSession,
    tenant_id: int,
    contact_id: int,
    requester: tuple[str, str, str],
    reason: str | None,
) -> tuple[Contact, str]:
    """The customer a request is linked to, and the words for its history. A customer without the
    requester's email (or, when they gave none, their phone) is linked only with a reason, which
    goes into the history: otherwise one click would hand one person's data to another. A phone
    the requester typed does not stand in for an email that differs."""
    from janus_api.crm.service import normalize_phone

    contact = await _contact(db, tenant_id, contact_id)
    name, email, phone = requester
    given = [
        ("email", email.strip().lower(), (contact.email or "").strip().lower()),
        ("phone", normalize_phone(phone) if phone.strip() else "", contact.phone_e164 or ""),
    ]
    given = [item for item in given if item[1]]
    words = f"linked to {contact.name or 'a customer'}"
    proof = given[:1]
    if not proof or proof[0][1] == proof[0][2]:
        return contact, words
    differs = [what for what, asked, theirs in given if asked != theirs]
    if " ".join(name.casefold().split()) != " ".join((contact.name or "").casefold().split()):
        differs.insert(0, "name")
    what = ", ".join(differs[:-1]) + f" and {differs[-1]}" if len(differs) > 1 else differs[0]
    what += " differ" if len(differs) > 1 else " differs"
    if not (reason and reason.strip()):
        raise ApiError(
            "link_mismatch",
            f"{contact.name or 'This customer'} does not match the person asking: the {what}."
            " Link them only if you are sure it is the same person, and say how you know.",
            409,
        )
    return contact, f"{words} although the {what}: {reason.strip()}"


async def create_request(
    db: AsyncSession, tenant_id: int, user: User, data: RequestIn, ip: str | None
) -> dict[str, Any]:
    settings = await settings_row(db, tenant_id)
    email = str(data.requesterEmail).lower() if data.requesterEmail else ""
    contact_id = int(data.contactId) if data.contactId else None
    linked = ""
    if contact_id is not None:
        requester = (data.requesterName, email, data.requesterPhone)
        linked = (await _link(db, tenant_id, contact_id, requester, data.linkReason))[1]
    assignee = int(data.assigneeId) if data.assigneeId else None
    if assignee is not None:
        await _member(db, tenant_id, assignee)
    r = PrivacyRequest(
        tenant_id=tenant_id,
        kind=data.kind,
        status="open",
        channel="manual",
        requester_name=data.requesterName.strip(),
        requester_email=email,
        requester_phone=data.requesterPhone.strip(),
        details=data.details.strip(),
        contact_id=contact_id or await match_person(db, tenant_id, email),
        verification="manually_verified" if data.verified else "unverified",
        verified_at=now() if data.verified else None,
        due_on=today() + timedelta(days=settings.due_days),
        assignee_id=assignee,
        created_by=user.id,
        notes=[],
    )
    logged = f"Logged by {user.name}; {linked}." if linked else f"Logged by {user.name}."
    _note(r, user.id, user.name, logged, "event")
    db.add(r)
    await db.flush()
    await db.refresh(r)
    record(
        db,
        "privacy.request_created",
        user_id=user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"request_id": r.id, "kind": r.kind, "channel": "manual"},
    )
    return await _out_one(db, r)


async def get_request(db: AsyncSession, tenant_id: int, request_id: int) -> PrivacyRequest:
    r = await db.scalar(
        select(PrivacyRequest).where(
            PrivacyRequest.tenant_id == tenant_id, PrivacyRequest.id == request_id
        )
    )
    if r is None:
        raise ApiError("not_found", "Request not found.", 404)
    return r


async def request_detail(db: AsyncSession, tenant_id: int, request_id: int) -> dict[str, Any]:
    r = await get_request(db, tenant_id, request_id)
    out = await _out_one(db, r)
    if r.contact_id:
        out["consent"] = await consent_log.state(db, tenant_id, r.contact_id)
    return out


async def update_request(
    db: AsyncSession,
    tenant_id: int,
    user: User,
    request_id: int,
    data: RequestPatch,
    ip: str | None,
) -> dict[str, Any]:
    r = await get_request(db, tenant_id, request_id)
    words: list[str] = []
    if data.contactId is not None:
        contact_id = None if data.contactId == "none" else int(data.contactId)
        if contact_id is not None:
            requester = (r.requester_name, r.requester_email, r.requester_phone)
            words.append((await _link(db, tenant_id, contact_id, requester, data.linkReason))[1])
        else:
            words.append("unlinked from the customer")
        r.contact_id = contact_id
    if data.assigneeId is not None:
        assignee = None if data.assigneeId == "none" else int(data.assigneeId)
        if assignee is not None:
            await _member(db, tenant_id, assignee)
        r.assignee_id = assignee
        name = (await _names(db, {assignee})).get(assignee or 0)
        words.append(f"assigned to {name}" if name else "unassigned")
    if data.verified and r.verification == "unverified":
        r.verification, r.verified_at = "manually_verified", now()
        words.append("identity verified by the team")
        if r.status == "awaiting_verification":
            r.status = "open"
            settings = await settings_row(db, tenant_id)
            r.due_on = today() + timedelta(days=settings.due_days)
    if data.dueOn is not None and data.dueOn != r.due_on:
        r.due_on = data.dueOn
        words.append(f"due date set to {data.dueOn.isoformat()}")
    if data.resolution is not None:
        r.resolution = data.resolution.strip()
    if data.status is not None and data.status != r.status:
        if r.status == "awaiting_verification" and data.status != "rejected":
            raise ApiError(
                "not_verified",
                "Verify who is asking first: they confirm by email, or mark them verified.",
                409,
            )
        r.status = data.status
        r.closed_at = now() if data.status in CLOSED else None
        words.append(f"status: {STATUSES[data.status]}")
    if words:
        _note(r, user.id, user.name, f"{user.name}: " + "; ".join(words) + ".", "event")
    if data.note and data.note.strip():
        _note(r, user.id, user.name, data.note.strip())
    r.updated_at = now()
    await db.flush()
    record(
        db,
        "privacy.request_updated",
        user_id=user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"request_id": r.id, "changes": "; ".join(words)[:300] or "note"},
    )
    return await _out_one(db, r)


async def search_people(db: AsyncSession, tenant_id: int, q: str) -> list[dict[str, Any]]:
    text = q.strip()
    if len(text) < 2:
        return []
    like = f"%{text.lower()}%"
    rows = (
        await db.scalars(
            select(Contact)
            .where(
                Contact.tenant_id == tenant_id,
                or_(
                    func.lower(Contact.name).like(like),
                    func.lower(Contact.email).like(like),
                    Contact.phone_e164.like(f"%{text}%"),
                ),
            )
            .order_by(Contact.name)
            .limit(20)
        )
    ).all()
    return [p for p in (_person(c) for c in rows) if p]


# ── Export (access) ──────────────────────────────────────────────────────────────────────────


def _iso(value: object) -> object:
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


def _files_of(contact_id: int, lead_ids: list[int], deal_ids: list[int]) -> ColumnElement[bool]:
    """Files and links kept on the person, their leads and their deals."""
    from janus_api.crm.models import CrmAttachment

    return or_(
        CrmAttachment.entity_type.in_(("contact", "customer"))
        & (CrmAttachment.entity_id == contact_id),
        (CrmAttachment.entity_type == "lead") & CrmAttachment.entity_id.in_(lead_ids or [0]),
        (CrmAttachment.entity_type == "deal") & CrmAttachment.entity_id.in_(deal_ids or [0]),
    )


async def _files_still_held(db: AsyncSession, tenant_id: int, keys: list[str]) -> set[str]:
    """The stored files among `keys` that a row the erasure keeps still points at. One file can
    sit in several rows: a sent quote's PDF is also the chat's copy of it and the original of its
    e-signed record, which an invoiced quote keeps."""
    from janus_api.backup.plan import FILE_COLUMNS
    from janus_api.core.db import Base

    if not keys:
        return set()
    tables = Base.metadata.tables
    # One array parameter shared by every branch: an IN list per branch would need a bind
    # parameter per key per column, past the driver's limit for a customer with years of files.
    wanted = any_(bindparam("keys", keys, type_=ARRAY(Text)))
    held = union(
        *(
            select(tables[name].c[column]).where(
                tables[name].c.tenant_id == tenant_id, tables[name].c[column] == wanted
            )
            for name, columns in FILE_COLUMNS.items()
            for column in columns
        )
    )
    return set((await db.scalars(held)).all())


def _rows(items: list[Any], fields: list[str]) -> list[dict[str, Any]]:
    return [{f: _iso(getattr(i, f)) for f in fields} for i in items]


def _ready(r: PrivacyRequest) -> int:
    if r.verification == "unverified":
        raise ApiError(
            "not_verified", "Verify who is asking before sharing or changing their data.", 409
        )
    if r.contact_id is None:
        raise ApiError("no_person", "Link the request to the customer it is about first.", 409)
    return r.contact_id


async def _lead_ids(db: AsyncSession, tenant_id: int, contact_id: int) -> list[int]:
    return list(
        (
            await db.scalars(
                select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.contact_id == contact_id)
            )
        ).all()
    )


async def build_export(db: AsyncSession, tenant_id: int, contact_id: int) -> dict[str, Any]:
    """Everything Janus holds about one person, as plain data."""
    from janus_api.calendars.models import Booking
    from janus_api.calls.models import CustomerCall
    from janus_api.channels.models import SuppressionEntry
    from janus_api.crm.email_tracking import EmailTracking
    from janus_api.crm.models import CrmAttachment
    from janus_api.crm.quote_models import CrmQuote
    from janus_api.finance.models import FinanceInvoice
    from janus_api.whatsapp.models import Conversation, Message

    c = await _contact(db, tenant_id, contact_id)
    leads = (
        await db.scalars(select(Lead).where(Lead.tenant_id == tenant_id, Lead.contact_id == c.id))
    ).all()
    lead_ids = [lead.id for lead in leads]

    async def all_of(query: Select[Any]) -> list[Any]:
        return list((await db.scalars(query)).all())

    deals = (
        await all_of(select(Deal).where(Deal.tenant_id == tenant_id, Deal.lead_id.in_(lead_ids)))
        if lead_ids
        else []
    )
    deal_ids = [d.id for d in deals]
    threads = await all_of(
        select(Conversation).where(
            Conversation.tenant_id == tenant_id, Conversation.contact_id == c.id
        )
    )
    messages = (
        await all_of(
            select(Message)
            .where(
                Message.tenant_id == tenant_id,
                Message.conversation_id.in_([t.id for t in threads]),
                Message.direction.in_(("inbound", "outbound")),
            )
            .order_by(Message.id)
            .limit(5000)
        )
        if threads
        else []
    )
    activity_scope = or_(
        Activity.contact_id == c.id,
        Activity.lead_id.in_(lead_ids or [0]),
        Activity.deal_id.in_(deal_ids or [0]),
    )
    field_scope = or_(
        (CustomFieldVal.entity_type == "contact") & (CustomFieldVal.entity_id == c.id),
        (CustomFieldVal.entity_type == "lead") & CustomFieldVal.entity_id.in_(lead_ids or [0]),
    )
    who = await _who(db, tenant_id, c)
    data = {
        "person": {
            "id": str(c.id),
            "name": c.name,
            "email": c.email,
            "phone": c.phone_e164,
            "whatsappUsernames": sorted({t.username for t in threads if t.username}),
            "company": c.company,
            "gstin": c.gstin,
            "placeOfSupply": c.place_of_supply,
            "whatsappOptIn": c.whatsapp_opt_in,
            "emailOptIn": c.email_opt_in,
            "doNotContact": c.do_not_contact,
            "createdAt": _iso(c.created_at),
            "erasedAt": _iso(c.erased_at),
            "mergedFrom": c.merged_from or [],
        },
        "leads": _rows(
            list(leads),
            ["id", "source", "source_label", "stage", "requirement", "campaign", "created_at"],
        ),
        "leadNotes": _rows(
            await all_of(
                select(LeadNote).where(
                    LeadNote.tenant_id == tenant_id, LeadNote.lead_id.in_(lead_ids or [0])
                )
            ),
            ["lead_id", "body", "created_at"],
        ),
        "customerNotes": _rows(
            await all_of(
                select(CustomerNote).where(
                    CustomerNote.tenant_id == tenant_id, CustomerNote.contact_id == c.id
                )
            ),
            ["body", "created_at"],
        ),
        "deals": _rows(deals, ["id", "name", "amount", "stage", "created_at"]),
        "activities": _rows(
            await all_of(select(Activity).where(Activity.tenant_id == tenant_id, activity_scope)),
            ["kind", "subject", "description", "due_at", "completed_at", "outcome", "created_at"],
        ),
        "feedbackAndIssues": _rows(
            await all_of(
                select(ContactEntry).where(
                    ContactEntry.tenant_id == tenant_id, ContactEntry.contact_id == c.id
                )
            ),
            ["entry_type", "subject", "body", "status", "created_at"],
        ),
        "messages": _rows(
            messages, ["conversation_id", "direction", "kind", "subject", "body", "created_at"]
        ),
        "calls": _rows(
            await all_of(
                select(CustomerCall).where(
                    CustomerCall.tenant_id == tenant_id, CustomerCall.contact_id == c.id
                )
            ),
            ["method", "direction", "status", "outcome", "duration_seconds", "notes", "created_at"],
        ),
        "bookings": _rows(
            await all_of(
                select(Booking).where(Booking.tenant_id == tenant_id, Booking.contact_id == c.id)
            ),
            ["starts_at", "ends_at", "name", "phone", "email", "requirement", "status"],
        ),
        "quotes": _rows(
            await all_of(
                select(CrmQuote).where(
                    CrmQuote.tenant_id == tenant_id, CrmQuote.deal_id.in_(deal_ids or [0])
                )
            ),
            ["number", "status", "issued_on", "total", "sent_at", "accepted_at"],
        ),
        "invoices": _rows(
            await all_of(
                select(FinanceInvoice).where(
                    FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.contact_id == c.id
                )
            ),
            ["number", "invoice_date", "customer", "buyer_gstin", "total_paise"],
        ),
        "customFields": _rows(
            await all_of(
                select(CustomFieldVal).where(CustomFieldVal.tenant_id == tenant_id, field_scope)
            ),
            ["entity_type", "field_def_id", "value_text", "value_number", "value_date"],
        ),
        "emailsSent": _rows(
            await all_of(
                select(EmailTracking).where(
                    EmailTracking.tenant_id == tenant_id, EmailTracking.contact_id == c.id
                )
            ),
            ["subject", "sent_at", "open_count", "click_count"],
        ),
        "doNotContactList": _rows(
            await all_of(
                select(SuppressionEntry).where(
                    SuppressionEntry.tenant_id == tenant_id,
                    SuppressionEntry.contact_id == c.id,
                )
            ),
            ["channel", "reason", "created_at"],
        ),
        "consentHistory": await consent_log.history(db, tenant_id, c.id),
        "callRecordings": await _call_recordings(db, tenant_id, c.id, lead_ids),
        "files": _rows(
            await all_of(
                select(CrmAttachment)
                .where(
                    CrmAttachment.tenant_id == tenant_id,
                    _files_of(c.id, lead_ids, deal_ids),
                )
                .order_by(CrmAttachment.id)
            ),
            ["entity_type", "kind", "filename", "content_type", "size_bytes", "url", "created_at"],
        ),
        "supportTickets": await support_privacy.export_rows(db, tenant_id, who),
        "workspaceRecords": await state_privacy.export_rows(
            db, tenant_id, who, await support_privacy.keys_of(db, tenant_id, who)
        ),
    }
    return data


AUDIO_NOTE = (
    "The audio of these calls is not in this file. Ask us and we will send the recordings "
    "we still hold."
)


async def _call_recordings(
    db: AsyncSession, tenant_id: int, contact_id: int, lead_ids: list[int]
) -> dict[str, Any]:
    """The person's recorded calls (callintel): when, how long, the transcript and the summary.
    The same calls erasure deletes (erasure_plan: call_recordings)."""
    from janus_api.callintel.models import CallRecording

    rows = (
        await db.scalars(
            select(CallRecording)
            .where(
                CallRecording.tenant_id == tenant_id,
                or_(
                    CallRecording.contact_id == contact_id,
                    CallRecording.lead_id.in_(lead_ids or [0]),
                ),
            )
            .order_by(CallRecording.id)
        )
    ).all()
    speakers = {"agent": "Agent", "customer": "Customer", "S1": "Speaker 1", "S2": "Speaker 2"}
    calls = []
    for r in rows:
        said = dict(r.summary or {})
        said.pop("provider", None)
        calls.append(
            {
                "id": str(r.id),
                "recordedAt": _iso(r.created_at),
                "provider": r.provider or ("browser" if r.source == "browser" else ""),
                "direction": r.direction,
                "answered": r.answered,
                "callSeconds": r.call_seconds,
                "status": r.status,
                "language": r.language,
                "audio": "held"
                if r.storage_key
                else "deleted"
                if r.audio_deleted_at
                else "not held",
                "transcript": [
                    {
                        "start": s.get("start"),
                        "end": s.get("end"),
                        "speaker": speakers.get(str(s.get("speaker"))),
                        "text": s.get("text"),
                    }
                    for s in r.segments or []
                ],
                "summary": said or None,
            }
        )
    return {"note": AUDIO_NOTE if calls else None, "calls": calls}


async def export_request(
    db: AsyncSession, tenant_id: int, user: User, request_id: int, ip: str | None
) -> dict[str, Any]:
    from janus_api.org.models import Tenant

    r = await get_request(db, tenant_id, request_id)
    contact_id = _ready(r)
    data = await build_export(db, tenant_id, contact_id)
    tenant = await db.get(Tenant, tenant_id)
    _note(r, user.id, user.name, f"{user.name} downloaded the data export.", "event")
    r.updated_at = now()
    record(
        db,
        "privacy.export_downloaded",
        user_id=user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"request_id": r.id, "contact_id": contact_id},
    )
    await db.flush()
    return {
        "about": "Everything this business holds about you in Janus, under the Digital "
        "Personal Data Protection Act, 2023.",
        "company": (tenant.display_name or tenant.name) if tenant else "",
        "reference": f"DPR-{r.id:05d}",
        "generatedAt": now().isoformat(),
        "data": data,
    }


# ── Erasure ──────────────────────────────────────────────────────────────────────────────────


async def _who(db: AsyncSession, tenant_id: int, c: Contact) -> Person:
    """The customer as copies of their details name them: with the records merged into them."""
    merged = c.merged_from or []
    ids = frozenset({c.id, *(int(m["id"]) for m in merged if m.get("id"))})
    names = tuple(n for n in (c.name, *(m.get("name") for m in merged)) if n)
    name = func.lower(func.btrim(Contact.name))
    shared = await db.scalars(
        select(name).where(
            Contact.tenant_id == tenant_id,
            name.in_({n.strip().lower() for n in names}),
            Contact.id.not_in(ids),
            Contact.erased_at.is_(None),
            Contact.archived_at.is_(None),
        )
    )
    return Person(
        id=c.id,
        ids=ids,
        names=names,
        emails=tuple(e for e in (c.email, *(m.get("email") for m in merged)) if e),
        phones=tuple(p for p in (c.phone_e164, *(m.get("phone") for m in merged)) if p),
        shared=frozenset(shared.all()),
    )


async def _count(db: AsyncSession, query: Select[Any]) -> int:
    return int(await db.scalar(select(func.count()).select_from(query.subquery())) or 0)


async def erasure_plan(db: AsyncSession, tenant_id: int, contact_id: int) -> dict[str, Any]:
    """What an erasure would change and keep, counted, without changing anything."""
    from janus_api.calendars.models import Booking
    from janus_api.callintel.models import CallRecording
    from janus_api.calls.models import CustomerCall
    from janus_api.crm.custom_objects import CustomRecordLink
    from janus_api.crm.models import CrmAttachment
    from janus_api.crm.quote_models import CrmQuote, CrmQuoteVersion
    from janus_api.finance.models import FinanceInvoice
    from janus_api.sources.models import RawEvent
    from janus_api.whatsapp.models import Conversation, Message

    c = await _contact(db, tenant_id, contact_id)
    lead_ids = await _lead_ids(db, tenant_id, c.id)
    leads0 = lead_ids or [0]
    deal_ids = list(
        (
            await db.scalars(
                select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id.in_(leads0))
            )
        ).all()
    )
    threads = list(
        (
            await db.scalars(
                select(Conversation.id).where(
                    Conversation.tenant_id == tenant_id, Conversation.contact_id == c.id
                )
            )
        ).all()
    )
    invoices = list(
        (
            await db.scalars(
                select(FinanceInvoice.number).where(
                    FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.contact_id == c.id
                )
            )
        ).all()
    )
    invoiced_quotes = select(FinanceInvoice.quote_id).where(
        FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.quote_id.is_not(None)
    )
    quotes = select(CrmQuote.id).where(
        CrmQuote.tenant_id == tenant_id, CrmQuote.deal_id.in_(deal_ids or [0])
    )
    who = await _who(db, tenant_id, c)
    items = [
        ("person", "Name, email, phone and company on the customer record", 1, "anonymise"),
        ("leads", "Leads: what they asked for, call recordings", len(lead_ids), "anonymise"),
        (
            "lead_notes",
            "Notes on their leads",
            await _count(
                db,
                select(LeadNote.id).where(
                    LeadNote.tenant_id == tenant_id, LeadNote.lead_id.in_(leads0)
                ),
            ),
            "anonymise",
        ),
        (
            "customer_notes",
            "Older notes on the customer",
            await _count(
                db,
                select(CustomerNote.id).where(
                    CustomerNote.tenant_id == tenant_id, CustomerNote.contact_id == c.id
                ),
            ),
            "anonymise",
        ),
        (
            "activities",
            "Notes, calls, meetings and tasks: subject and details",
            await _count(
                db,
                select(Activity.id).where(
                    Activity.tenant_id == tenant_id,
                    or_(
                        Activity.contact_id == c.id,
                        Activity.lead_id.in_(leads0),
                        Activity.deal_id.in_(deal_ids or [0]),
                    ),
                ),
            ),
            "anonymise",
        ),
        ("deals", "Deal names and next steps", len(deal_ids), "anonymise"),
        (
            "entries",
            "Feedback and issues",
            await _count(
                db,
                select(ContactEntry.id).where(
                    ContactEntry.tenant_id == tenant_id, ContactEntry.contact_id == c.id
                ),
            ),
            "anonymise",
        ),
        (
            "messages",
            "WhatsApp and email messages",
            await _count(
                db,
                select(Message.id).where(
                    Message.tenant_id == tenant_id, Message.conversation_id.in_(threads or [0])
                ),
            ),
            "anonymise",
        ),
        (
            "calls",
            "Call notes",
            await _count(
                db,
                select(CustomerCall.id).where(
                    CustomerCall.tenant_id == tenant_id, CustomerCall.contact_id == c.id
                ),
            ),
            "anonymise",
        ),
        (
            "call_recordings",
            "Call recordings, transcripts and call summaries",
            await _count(
                db,
                select(CallRecording.id).where(
                    CallRecording.tenant_id == tenant_id,
                    or_(CallRecording.contact_id == c.id, CallRecording.lead_id.in_(leads0)),
                ),
            ),
            "delete",
        ),
        (
            "bookings",
            "Booked meetings: name, phone, email",
            await _count(
                db,
                select(Booking.id).where(
                    Booking.tenant_id == tenant_id, Booking.contact_id == c.id
                ),
            ),
            "anonymise",
        ),
        (
            "custom_fields",
            "Custom field values",
            await _count(
                db,
                select(CustomFieldVal.id).where(
                    CustomFieldVal.tenant_id == tenant_id,
                    or_(
                        (CustomFieldVal.entity_type == "contact")
                        & (CustomFieldVal.entity_id == c.id),
                        (CustomFieldVal.entity_type == "lead")
                        & CustomFieldVal.entity_id.in_(leads0),
                    ),
                ),
            ),
            "delete",
        ),
        (
            "attachments",
            "Files attached to the customer, their leads or deals",
            await _count(
                db,
                select(CrmAttachment.id).where(
                    CrmAttachment.tenant_id == tenant_id, _files_of(c.id, lead_ids, deal_ids)
                ),
            ),
            "delete",
        ),
        (
            "custom_record_links",
            "Links from custom records to the person, their leads and deals",
            await _count(
                db,
                select(CustomRecordLink.id).where(
                    CustomRecordLink.tenant_id == tenant_id,
                    or_(
                        (CustomRecordLink.target_type == "customer")
                        & (CustomRecordLink.target_id == c.id),
                        (CustomRecordLink.target_type == "lead")
                        & CustomRecordLink.target_id.in_(leads0),
                        (CustomRecordLink.target_type == "deal")
                        & CustomRecordLink.target_id.in_(deal_ids or [0]),
                    ),
                ),
            ),
            "delete",
        ),
        (
            "support_tickets",
            "Support tickets: their name, what they wrote, and their details in the subject",
            await support_privacy.count_of(db, tenant_id, who),
            "anonymise",
        ),
        (
            "workspace_records",
            "Support conversations, feedback, renewals, projects and Finance customer entries"
            " that name them",
            len(
                await state_privacy.export_rows(
                    db, tenant_id, who, await support_privacy.keys_of(db, tenant_id, who)
                )
            ),
            "anonymise",
        ),
        (
            "lead_forms",
            "Original form submissions and imported rows",
            await _count(
                db,
                select(RawEvent.id).where(
                    RawEvent.tenant_id == tenant_id, RawEvent.contact_id == c.id
                ),
            ),
            "anonymise",
        ),
        (
            "quotes",
            "Quotes not invoiced: who accepted, billing and shipping address",
            await _count(db, quotes.where(CrmQuote.id.not_in(invoiced_quotes))),
            "anonymise",
        ),
        (
            "quote_documents",
            "Quote copies sent to them: the quote link, PDFs and their e-signatures",
            await _count(
                db,
                select(CrmQuoteVersion.id).where(
                    CrmQuoteVersion.tenant_id == tenant_id,
                    CrmQuoteVersion.quote_id.in_(quotes.where(CrmQuote.id.not_in(invoiced_quotes))),
                    CrmQuoteVersion.document.is_not(None),
                ),
            ),
            "anonymise",
        ),
        (
            "invoiced_quotes",
            "Quotes that became invoices",
            await _count(db, quotes.where(CrmQuote.id.in_(invoiced_quotes))),
            "retain",
        ),
        ("invoices", "GST tax invoices", len(invoices), "retain"),
    ]
    return {
        "person": _person(c),
        "alreadyErased": c.erased_at is not None,
        "items": [
            {
                "key": key,
                "label": label,
                "count": count,
                "action": action,
                "reason": (INVOICE_REASON if key in ("invoices", "invoiced_quotes") else None),
            }
            for key, label, count, action in items
            if count or key == "person"
        ],
        "retainedInvoices": invoices,
        "afterwards": "Consent for every purpose is recorded as withdrawn, running sequences "
        "stop, and the record is marked do not contact. Audit log entries keep only record "
        "numbers.",
    }


async def erasure_preview(db: AsyncSession, tenant_id: int, request_id: int) -> dict[str, Any]:
    r = await get_request(db, tenant_id, request_id)
    return await erasure_plan(db, tenant_id, _ready(r))


async def erase(
    db: AsyncSession,
    tenant_id: int,
    user: User,
    request_id: int,
    confirm: str,
    ip: str | None,
) -> dict[str, Any]:
    from janus_api.calendars.models import Booking
    from janus_api.callintel.models import CallRecording
    from janus_api.calls.models import CustomerCall
    from janus_api.channels.models import OutboundMessage, SuppressionEntry
    from janus_api.core import blobstore
    from janus_api.crm import quotes_privacy
    from janus_api.crm.ai_record import RecordBrief
    from janus_api.crm.attachments import not_removed, remove_stored, retry_removals
    from janus_api.crm.custom_objects import unlink_targets
    from janus_api.crm.duplicates import erase_matches
    from janus_api.crm.email_tracking import EmailTracking
    from janus_api.crm.models import CrmAttachment
    from janus_api.crm.sequences import stop_for_contact
    from janus_api.finance.models import FinanceInvoice
    from janus_api.sources.models import RawEvent
    from janus_api.whatsapp.models import ChatMedia, Conversation, Message

    r = await get_request(db, tenant_id, request_id)
    if r.kind != "erasure":
        raise ApiError("not_erasure", "Only an erasure request can erase a person.", 409)
    if r.status in CLOSED:
        raise ApiError("request_closed", "This request is already closed.", 409)
    if confirm.strip() != "ERASE":
        raise ApiError("confirm_required", "Type ERASE to confirm.", 422)
    contact_id = _ready(r)
    plan = await erasure_plan(db, tenant_id, contact_id)
    if plan["alreadyErased"]:
        raise ApiError("already_erased", "This person's details were already erased.", 409)
    c = await db.scalar(
        select(Contact)
        .where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
        .with_for_update()
    )
    assert c is not None
    old_email = (c.email or "").lower()
    old_phone = c.phone_e164 or ""
    # Tickets and the screens' saved records name the person in free text, so they are found and
    # cleared by who it was.
    who = await _who(db, tenant_id, c)
    tickets = await support_privacy.erase_customer(db, tenant_id, who)
    projects = await state_privacy.erase_customer(db, tenant_id, who, tickets, user.id)
    await projects_privacy.erase_client(db, tenant_id, who, projects)
    await erase_matches(db, tenant_id, who.ids)
    # The withdrawal is logged while the record still says who it was about (only ids stay).
    await consent_log.record_many(
        db,
        c,
        list(consent_log.PURPOSES),
        "withdrawn",
        "privacy_request",
        user_id=user.id,
        note=f"Erasure request DPR-{r.id:05d}",
    )
    await stop_for_contact(db, tenant_id, c.id, "dnd")
    lead_ids = await _lead_ids(db, tenant_id, c.id)
    leads0 = lead_ids or [0]
    deal_ids = list(
        (
            await db.scalars(
                select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id.in_(leads0))
            )
        ).all()
    )
    has_invoices = bool(plan["retainedInvoices"])

    c.name = f"Erased person {c.id}"
    c.email = None
    c.phone_e164 = None
    c.company = ""
    c.whatsapp_opt_in = c.email_opt_in = False
    c.email_tracking_opt_out = True
    c.do_not_contact = True
    c.consent_source = "Erased on request"
    c.consent_updated_at = now()
    c.erased_at = now()
    c.merged_from = None
    # The records merged into them are the same person: a screen still naming one is not kept.
    await db.execute(
        update(Contact)
        .where(Contact.tenant_id == tenant_id, Contact.id.in_(who.ids - {c.id}))
        .values(erased_at=c.erased_at)
    )
    if not has_invoices:
        # With an invoice the GSTIN stays: the invoice carries its own copy, and the record is
        # the buyer's business identity for GST, not personal data about them.
        c.gstin = None
        c.place_of_supply = None

    await db.execute(
        update(Lead)
        .where(Lead.tenant_id == tenant_id, Lead.contact_id == c.id)
        .values(requirement="", recording_reference=None, recording_url=None, lost_reason="")
    )
    await db.execute(
        update(LeadNote)
        .where(LeadNote.tenant_id == tenant_id, LeadNote.lead_id.in_(leads0))
        .values(body=ERASED)
    )
    await db.execute(
        update(CustomerNote)
        .where(CustomerNote.tenant_id == tenant_id, CustomerNote.contact_id == c.id)
        .values(body=ERASED)
    )
    await db.execute(
        update(Activity)
        .where(
            Activity.tenant_id == tenant_id,
            or_(
                Activity.contact_id == c.id,
                Activity.lead_id.in_(leads0),
                Activity.deal_id.in_(deal_ids or [0]),
            ),
        )
        .values(subject=ERASED, description="", outcome_note="", owner_hidden_text=None)
    )
    if deal_ids:
        await db.execute(
            update(Deal)
            .where(Deal.tenant_id == tenant_id, Deal.id.in_(deal_ids))
            .values(name=func.concat("Deal ", Deal.id), next_step=None, lost_reason="")
        )
    await db.execute(
        update(ContactEntry)
        .where(ContactEntry.tenant_id == tenant_id, ContactEntry.contact_id == c.id)
        .values(subject=ERASED, body="")
    )
    threads = list(
        (
            await db.scalars(
                select(Conversation.id).where(
                    Conversation.tenant_id == tenant_id, Conversation.contact_id == c.id
                )
            )
        ).all()
    )
    blobs: list[str] = []
    if threads:
        await db.execute(
            update(Conversation)
            .where(Conversation.tenant_id == tenant_id, Conversation.id.in_(threads))
            .values(last_message_body=None, subject=None, external_id=None, username=None)
        )
        # Anything still waiting to go out is not sent.
        await db.execute(
            update(Message)
            .where(
                Message.tenant_id == tenant_id,
                Message.conversation_id.in_(threads),
                Message.status.in_(("queued", "sending")),
            )
            .values(status="failed", error_code="erased")
        )
        await db.execute(
            update(Message)
            .where(Message.tenant_id == tenant_id, Message.conversation_id.in_(threads))
            .values(body=ERASED, payload={"erased": True}, subject=None)
        )
        blobs += [
            k
            for k in (
                await db.scalars(
                    select(ChatMedia.storage_key).where(
                        ChatMedia.tenant_id == tenant_id,
                        ChatMedia.conversation_id.in_(threads),
                        ChatMedia.storage_key.is_not(None),
                    )
                )
            ).all()
            if k
        ]
        await db.execute(
            update(ChatMedia)
            .where(ChatMedia.tenant_id == tenant_id, ChatMedia.conversation_id.in_(threads))
            .values(status="failed", error_code="erased", storage_key=None, filename=ERASED)
        )
    await db.execute(
        update(CustomerCall)
        .where(CustomerCall.tenant_id == tenant_id, CustomerCall.contact_id == c.id)
        .values(notes="")
    )
    # Recordings, transcripts and call summaries go entirely, with their audio files.
    recordings = or_(CallRecording.contact_id == c.id, CallRecording.lead_id.in_(leads0))
    blobs += [
        k
        for k in (
            await db.scalars(
                select(CallRecording.storage_key).where(
                    CallRecording.tenant_id == tenant_id,
                    recordings,
                    CallRecording.storage_key.is_not(None),
                )
            )
        ).all()
        if k
    ]
    await db.execute(delete(CallRecording).where(CallRecording.tenant_id == tenant_id, recordings))
    await db.execute(
        update(Booking)
        .where(Booking.tenant_id == tenant_id, Booking.contact_id == c.id)
        .values(name=c.name, phone=None, email=None, requirement="")
    )
    await db.execute(
        delete(CustomFieldVal).where(
            CustomFieldVal.tenant_id == tenant_id,
            or_(
                (CustomFieldVal.entity_type == "contact") & (CustomFieldVal.entity_id == c.id),
                (CustomFieldVal.entity_type == "lead") & CustomFieldVal.entity_id.in_(leads0),
            ),
        )
    )
    attachment_scope = _files_of(c.id, lead_ids, deal_ids)
    files = [
        k
        for k in (
            await db.scalars(
                select(CrmAttachment.storage_key).where(
                    CrmAttachment.tenant_id == tenant_id, attachment_scope
                )
            )
        ).all()
        if k
    ]
    await db.execute(
        delete(CrmAttachment).where(CrmAttachment.tenant_id == tenant_id, attachment_scope)
    )
    await db.execute(
        update(RawEvent)
        .where(RawEvent.tenant_id == tenant_id, RawEvent.contact_id == c.id)
        .values(payload={"erased": True})
    )
    await db.execute(
        delete(RecordBrief).where(
            RecordBrief.tenant_id == tenant_id,
            or_(
                (RecordBrief.record_kind.in_(("contact", "customer")))
                & (RecordBrief.record_id == c.id),
                (RecordBrief.record_kind == "lead") & RecordBrief.record_id.in_(leads0),
                (RecordBrief.record_kind == "deal") & RecordBrief.record_id.in_(deal_ids or [0]),
            ),
        )
    )
    # Custom records stop pointing at the person, their leads and deals; a record that needed
    # that link is marked for someone to look at.
    await unlink_targets(db, tenant_id, "customer", [c.id])
    await unlink_targets(db, tenant_id, "lead", lead_ids)
    await unlink_targets(db, tenant_id, "deal", deal_ids)
    await db.execute(
        update(EmailTracking)
        .where(EmailTracking.tenant_id == tenant_id, EmailTracking.contact_id == c.id)
        .values(subject=ERASED)
    )
    await db.execute(
        update(OutboundMessage)
        .where(OutboundMessage.tenant_id == tenant_id, OutboundMessage.contact_id == c.id)
        .values(recipient="", rendered_params=None, payload=None)
    )
    addresses = [a for a in (old_email, old_phone.lower()) if a]
    await db.execute(
        delete(SuppressionEntry).where(
            SuppressionEntry.tenant_id == tenant_id,
            or_(
                SuppressionEntry.contact_id == c.id,
                SuppressionEntry.recipient.in_(addresses or [""]),
            ),
        )
    )
    invoiced_quotes = select(FinanceInvoice.quote_id).where(
        FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.quote_id.is_not(None)
    )
    blobs += await quotes_privacy.erase_customer(db, tenant_id, deal_ids, invoiced_quotes)
    # Files go last, once the rows that pointed at them are gone in this transaction, unless a
    # kept row still holds one. One that storage refuses is retried by the worker until it is
    # gone, and the request says so.
    held = await _files_still_held(db, tenant_id, files + blobs)
    refused = [key for key in files if key not in held and not remove_stored(key)]
    for key in (key for key in blobs if key not in held):
        try:
            await blobstore.delete(key)
        except OSError as error:
            not_removed(key, error)
            refused.append(key)
    retry_removals(db, tenant_id, refused)
    still = (
        f" {len(refused)} stored file(s) could not be removed yet; Janus keeps trying until"
        " they are gone."
        if refused
        else ""
    )
    erased_at = now()
    r.erasure = {
        "at": erased_at.isoformat(),
        "by": str(user.id),
        "byName": user.name,
        "items": plan["items"],
        "retainedInvoices": plan["retainedInvoices"],
        "filesNotRemovedYet": len(refused),
    }
    r.status, r.closed_at, r.updated_at = "completed", erased_at, erased_at
    if not r.resolution:
        r.resolution = (
            "Personal data erased. "
            + (
                f"{len(plan['retainedInvoices'])} GST invoice(s) kept as the law requires."
                if plan["retainedInvoices"]
                else "Nothing needed to be kept."
            )
            + still
        )
    _note(r, user.id, user.name, f"{user.name} erased this person's details.{still}", "event")
    record(
        db,
        "privacy.person_erased",
        user_id=user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={
            "request_id": r.id,
            "contact_id": c.id,
            "invoices_kept": len(plan["retainedInvoices"]),
            "leads": len(lead_ids),
        },
    )
    await db.flush()
    return await _out_one(db, r)
