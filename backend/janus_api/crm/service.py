import hashlib
import json
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from zoneinfo import ZoneInfo

import phonenumbers
from pydantic import ValidationError
from sqlalchemy import (
    ColumnElement,
    Select,
    case,
    delete,
    false,
    func,
    literal,
    or_,
    select,
    text,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.models import AuditLog
from janus_api.audit.service import customer_named, record
from janus_api.auth.models import User
from janus_api.business.service import end_runs_about, enqueue_event
from janus_api.core import paging
from janus_api.core.errors import ApiError, ProcessingError
from janus_api.core.money import inr_exact, rupees_to_paise
from janus_api.core.phones import phone_like
from janus_api.core.security import now
from janus_api.crm import background, crm_access, schemas
from janus_api.crm.field_security import safe_sort, searchable, task_text_column, text_like
from janus_api.crm.models import (
    Activity,
    Contact,
    CrmAccount,
    Deal,
    Lead,
)
from janus_api.crm.schemas import (
    _SOURCE_LABELS,
    CapturedContact,
    ContactOut,
    LeadOut,
    LeadSource,
    ManualLeadIn,
)
from janus_api.org.service import (
    active_member,
    membership_for_user,
    reports_under,
    teammate_user_ids,
)
from janus_api.sources.models import IngestReceipt, SourceConnection

IST = ZoneInfo("Asia/Kolkata")


def normalize_phone(value: str | None) -> str | None:
    if not value:
        return None
    try:
        number = phonenumbers.parse(value, "IN")
    except phonenumbers.NumberParseException as error:
        raise ProcessingError("invalid_phone") from error
    if not phonenumbers.is_valid_number(number) or number.extension:
        raise ProcessingError("invalid_phone")
    return str(phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164))


async def _billing_account(db: AsyncSession, c: Contact) -> CrmAccount | None:
    """The company whose billing profile this person uses, if they are in one."""
    return await db.get(CrmAccount, c.account_id) if c.account_id else None


def _contact_out(c: Contact, account: CrmAccount | None = None) -> ContactOut:
    # One GST profile per customer: the company's for its people, else the person's own.
    billing: Contact | CrmAccount = account if account is not None else c
    return ContactOut(
        id=str(c.id),
        name=c.name,
        phone=c.phone_e164,
        email=c.email,
        company=c.company,
        whatsappOptIn=c.whatsapp_opt_in,
        emailOptIn=bool(c.email_opt_in),
        accountId=str(c.account_id) if c.account_id else None,
        doNotContact=c.do_not_contact,
        consentSource=c.consent_source,
        consentUpdatedAt=c.consent_updated_at,
        billingOn="company" if account is not None else "person",
        paymentTerms=billing.payment_terms,
        creditLimit=billing.credit_limit,
        gstin=billing.gstin,
        placeOfSupply=billing.place_of_supply,
        archivedAt=c.archived_at,
    )


async def next_in_rotation(db: AsyncSession, tenant_id: int, crm_id: int) -> int | None:
    """The next active member of the workspace's round-robin, or None when it is not on.

    The workspace row is locked while the turn moves on, so leads arriving at the same moment
    go to different people; people who left the company are skipped.
    """
    from janus_api.crm.models import CrmWorkspace

    ws = await db.scalar(
        select(CrmWorkspace)
        .where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == crm_id)
        .with_for_update()
    )
    if ws is None or ws.assignment_mode != "round_robin" or not ws.assignment_members:
        return None
    members = list(ws.assignment_members)
    for step in range(1, len(members) + 1):
        index = (ws.assignment_cursor + step) % len(members)
        if await active_member(db, tenant_id, members[index]):
            ws.assignment_cursor = index
            return members[index]
    return None


async def lock_leads(db: AsyncSession, tenant_id: int) -> None:
    """The company's lead lock, held to the end of the transaction: new leads and contacts of one
    company are made one at a time, so a check made under it (a key already used, a contact with
    open leads) still holds when the lead is written. Taking it again in the same transaction is
    free."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"crm:{tenant_id}"}
    )


async def keyed(
    db: AsyncSession, tenant_id: int, connection_id: int, key: str, payload: Mapping[str, Any]
) -> tuple[IngestReceipt, bool]:
    """The receipt of a write sent with an Idempotency-Key: (its receipt, True) for a retry of the
    same request, (a new receipt, False) the first time. The same key with another request is
    refused. Requests with one key wait for each other, so a retry sent at once is a retry."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"crm-key:{tenant_id}:{connection_id}:{key}"},
    )
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    found = await db.scalar(
        select(IngestReceipt).where(
            IngestReceipt.tenant_id == tenant_id,
            IngestReceipt.connection_id == connection_id,
            IngestReceipt.idempotency_key == key,
        )
    )
    if found is not None:
        if found.payload_hash != digest:
            raise ApiError(
                "idempotency_key_reused",
                "This Idempotency-Key was used for a different request. Send a new key.",
                422,
            )
        return found, True
    receipt = IngestReceipt(
        tenant_id=tenant_id,
        connection_id=connection_id,
        idempotency_key=key,
        payload_hash=digest,
        received_day=now().date(),
    )
    db.add(receipt)
    await db.flush()
    return receipt, False


async def once_per_key(
    db: AsyncSession,
    tenant_id: int,
    key: str | None,
    scope: str,
    payload: Mapping[str, Any],
    make: Callable[[], Awaitable[int]],
) -> tuple[int, bool]:
    """Makes an activity or note (`make` returns its id) once per Idempotency-Key: a retry of the
    same request returns the first one's id. Returns (id, made now). Without a key it is made."""
    if not key:
        return await make(), True
    connection = await manual_connection(db, tenant_id)
    receipt, again = await keyed(db, tenant_id, connection.id, f"{scope}:{key}", payload)
    if again:
        made = await db.scalar(
            select(Activity.id).where(
                Activity.tenant_id == tenant_id, Activity.receipt_id == receipt.id
            )
        )
        if made is None:
            raise ApiError("not_found", "What this request made is no longer there.", 404)
        return made, False
    made = await make()
    await db.execute(
        update(Activity)
        .where(Activity.tenant_id == tenant_id, Activity.id == made)
        .values(receipt_id=receipt.id)
    )
    return made, True


async def capture(
    db: AsyncSession,
    tenant_id: int,
    receipt_id: int,
    fields: dict[str, str],
    owner_id: int | None,
    source: str = "webhook",
    actor_id: int | None = None,
    crm_id: int | None = None,
    owner_fixed: bool = False,
    *,
    rotate: bool = True,
    rotation: Callable[[], Awaitable[int | None]] | None = None,
    stage: str | None = None,
    repeat_mode: str = "new_lead",
    source_label: str | None = None,
    contact_id: int | None = None,
    keep_names: bool = False,
) -> tuple[int, int, str]:
    """A contact and lead from an enquiry (a source, an import, a chat, a person typing it).

    rotate: whether a turn may choose the owner (off for a fixed person); rotation: the route's
    own round-robin (default: the CRM's). repeat_mode "open_lead": a known customer's enquiry
    joins their open lead in this CRM as a note instead of a new lead ("added_to_lead").
    contact_id: a customer already known by other means (a Messenger or Instagram chat, where
    there is no phone or email to find them by). keep_names: a person's integration sent it, so
    it only fills gaps in a known customer's name and company, like a form.
    """
    try:
        data = CapturedContact.model_validate(fields)
    except ValidationError as error:
        for e in error.errors():
            if "email" in (e.get("loc") or ()):
                raise ProcessingError("invalid_email") from error
        raise ProcessingError("invalid_contact_fields") from error
    phone = normalize_phone(data.phone)
    email = str(data.email).casefold() if data.email else None
    if not phone and not email and contact_id is None:
        raise ProcessingError("missing_contact_identity")
    # ponytail: serialize merges per tenant; use identity-specific locks if throughput requires it.
    await lock_leads(db, tenant_id)
    known = (
        await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
        )
        if contact_id is not None
        else None
    )
    if contact_id is not None and known is None:
        raise ProcessingError("missing_contact_identity")
    by_phone = known or (
        await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.phone_e164 == phone)
        )
        if phone
        else None
    )
    by_email = (
        await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.email == email)
        )
        if email
        else None
    )
    if by_phone and by_email and by_phone.id != by_email.id:
        raise ProcessingError("contact_identity_conflict")
    contact = by_phone or by_email
    result = "merged" if contact else "new_profile"
    # What a typed lead changed on the customer the team already had, recorded as an edit is.
    renamed: dict[str, str] = {}
    if contact is None:
        contact = Contact(
            tenant_id=tenant_id, name=data.name, phone_e164=phone, email=email, company=data.company
        )
        db.add(contact)
    else:
        # Conflicting identifiers require a human decision; never silently join two people.
        if (phone and contact.phone_e164 and phone != contact.phone_e164) or (
            email and contact.email and email != contact.email
        ):
            raise ProcessingError("contact_identity_conflict")
        if actor_id is not None and not keep_names:
            # A person typing the lead in means it: their name and company win.
            for field, typed in (("name", data.name), ("company", data.company)):
                before = getattr(contact, field) or ""
                if typed:
                    # Set first: text sent back as shown keeps the stored text (`keep_stored_text`).
                    setattr(contact, field, typed)
                    if getattr(contact, field) != before:
                        renamed |= {f"from_{field}": before, f"to_{field}": getattr(contact, field)}
        else:
            # A form, file or chat only fills gaps; a repeat enquiry ("Asha") never overwrites a
            # name or company the team already has for this customer.
            contact.name = contact.name or data.name
            contact.company = contact.company or data.company
        contact.phone_e164 = contact.phone_e164 or phone
        contact.email = contact.email or email
    await db.flush()
    if contact.company and (contact.account_id is None or "to_company" in renamed):
        from janus_api.crm.accounts import link_to_company

        await link_to_company(db, tenant_id, contact, actor_id)
    if owner_id is not None and not await active_member(db, tenant_id, owner_id):
        owner_id = None
    if crm_id is None:
        from janus_api.crm.crm_workspace import ensure_default_crm

        crm_id = await ensure_default_crm(db, tenant_id, actor_id or 0)
    if repeat_mode == "open_lead" and result == "merged" and actor_id is None:
        joined = await _join_open_lead(
            db, tenant_id, contact, crm_id, data, receipt_id, source_label
        )
        if joined is not None:
            return contact.id, joined, "added_to_lead"
    repeat_owner = None
    if result == "merged" and actor_id is None and not owner_fixed:
        # A repeat enquiry from a customer someone already looks after goes to that person, not to
        # whoever set up the source: the customer keeps their rep.
        repeat_owner = await db.scalar(
            select(Lead.owner_id)
            .where(
                Lead.tenant_id == tenant_id,
                Lead.contact_id == contact.id,
                Lead.owner_id.is_not(None),
            )
            .order_by(Lead.id.desc())
            .limit(1)
        )
        if repeat_owner is not None and await active_member(db, tenant_id, repeat_owner):
            owner_id = repeat_owner
        else:
            repeat_owner = None
    if actor_id is None and not owner_fixed and repeat_owner is None and rotate:
        # Not typed in by a person (a source, an import, WhatsApp): a workspace on round-robin hands
        # it to the next person in turn. A lead someone types in stays theirs, whatever its label.
        turn = await (rotation() if rotation else next_in_rotation(db, tenant_id, crm_id))
        if turn is not None:
            owner_id = turn
    lead = Lead(
        tenant_id=tenant_id,
        crm_id=crm_id,
        contact_id=contact.id,
        receipt_id=receipt_id,
        owner_id=owner_id,
        source=source,
        stage=stage or "new",
        source_label=source_label,
        recording_reference=data.recording_reference,
        requirement=data.requirement,
        campaign=data.campaign,
        recording_url=str(data.recording_url) if data.recording_url else None,
    )
    db.add(lead)
    await db.flush()
    record(
        db,
        "lead.captured",
        user_id=actor_id,
        tenant_id=tenant_id,
        details={
            "lead_id": lead.id,
            "contact_id": contact.id,
            "receipt_id": receipt_id,
            "result": result,
            **renamed,
        },
    )
    await enqueue_event(db, tenant_id, "lead_created", {"lead_id": lead.id})
    if result == "new_profile":
        from janus_api.developers.outbound import emit

        await emit(db, tenant_id, "customer.created", {"contact_id": contact.id})
    from janus_api.crm import notifications

    await notifications.lead_given(
        db, tenant_id, lead.id, owner_id, contact.name, source, lead.requirement or "", actor_id
    )
    return contact.id, lead.id, result


async def _join_open_lead(
    db: AsyncSession,
    tenant_id: int,
    contact: Contact,
    crm_id: int,
    data: CapturedContact,
    receipt_id: int,
    source_label: str | None,
) -> int | None:
    """A repeat enquiry from a customer with an open lead in this CRM: a note on that lead (by
    nobody, so it is not counted as the team's reply), and the lead moves to the top."""
    lead = await db.scalar(
        select(Lead)
        .where(
            Lead.tenant_id == tenant_id,
            Lead.contact_id == contact.id,
            Lead.crm_id == crm_id,
            Lead.stage.not_in(("converted", "lost")),
        )
        .order_by(Lead.id.desc())
        .limit(1)
    )
    if lead is None:
        return None
    parts = [f"Repeat enquiry{' from ' + source_label if source_label else ''}."]
    if data.requirement:
        parts.append(data.requirement)
    if data.campaign:
        parts.append(f"Campaign: {data.campaign}")
    body = " ".join(parts)[:2000]
    # In the one notes store (crm/notes.py), by nobody and not 'manual', so it is neither the
    # team's reply nor the lead's first touch.
    db.add(
        Activity(
            tenant_id=tenant_id,
            kind="note",
            subject="Repeat enquiry",
            description=body,
            lead_id=lead.id,
            contact_id=contact.id,
            completed_at=now(),
            source="automation",
            crm_id=crm_id,
        )
    )
    lead.last_activity_at = now()
    if not lead.requirement and data.requirement:
        lead.requirement = data.requirement
    if not lead.campaign and data.campaign:
        lead.campaign = data.campaign
    await db.flush()
    record(
        db,
        "lead.repeat_enquiry",
        tenant_id=tenant_id,
        details={"lead_id": lead.id, "contact_id": contact.id, "receipt_id": receipt_id},
    )
    return lead.id


_LEGACY_SOURCE_MAP: dict[str, LeadSource] = {
    "linkedin": "manual",
    "meta_ads": "manual",
    "facebook": "meta_lead_ads",
    "instagram": "meta_lead_ads",
}


def canonical_source(value: str) -> LeadSource:
    """Keep older captured values inside the current lead-source contract."""
    if value in _LEGACY_SOURCE_MAP:
        return _LEGACY_SOURCE_MAP[value]
    if value in {
        "website",
        "whatsapp",
        "email",
        "phone_call",
        "webhook",
        "api",
        "csv_import",
        "meta_lead_ads",
        "messenger",
        "instagram_dm",
        "indiamart",
        "manual",
        "referral",
        "booking_link",
    }:
        return cast(LeadSource, value)
    return "manual"


def lead_out(lead: Lead, contact: Contact | None = None, owner: User | None = None) -> LeadOut:
    return LeadOut(
        id=str(lead.id),
        crmId=str(lead.crm_id),
        customerId=str(lead.contact_id),
        contactName=contact.name if contact else "",
        phone=contact.phone_e164 if contact else None,
        email=contact.email if contact else None,
        company=contact.company if contact else "",
        whatsappOptIn=contact.whatsapp_opt_in if contact else False,
        doNotContact=contact.do_not_contact if contact else False,
        consentSource=contact.consent_source if contact else None,
        consentUpdatedAt=contact.consent_updated_at if contact else None,
        source=canonical_source(lead.source),
        sourceLabel=lead.source_label,
        stage=lead.stage,
        ownerId=str(lead.owner_id) if lead.owner_id else None,
        ownerName=owner.name if owner else None,
        requirement=lead.requirement,
        requirementStatus=lead.requirement_status,
        campaign=lead.campaign,
        recordingUrl=lead.recording_url,
        recordingReference=lead.recording_reference,
        createdAt=lead.created_at,
        lastActivityAt=lead.last_activity_at,
        nextFollowUpOn=lead.next_follow_up_on,
        lostCategory=lead.lost_category,
        lostReason=lead.lost_reason,
        lostAt=lead.lost_at,
    )


def set_lost(
    item: Lead | Deal, stage: str, category: str | None, note: str, when: datetime
) -> None:
    """Records why a lead or deal was lost and when; it keeps the first day it was lost."""
    if stage != "lost":
        item.lost_category, item.lost_reason, item.lost_at = None, "", None
        return
    item.lost_category, item.lost_reason = category, note
    if item.lost_at is None:
        item.lost_at = when


async def visible_owners(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str]
) -> list[int] | None:
    if "leads:read_all" in permissions:
        return None
    owners = [user_id]
    if "leads:read_team" in permissions:
        # Include teammates (flat team membership) + anyone under me in reporting line
        owners.extend(await teammate_user_ids(db, tenant_id, user_id))
        mid = await membership_for_user(db, tenant_id, user_id)
        if mid is not None:
            subordinates = await reports_under(db, tenant_id, mid)
            owners.extend(uid for uid in subordinates if uid not in owners)
    return list(dict.fromkeys(owners))  # deduplicate, preserve order


async def _assignment_scope(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], new_owner: int | None
) -> list[Any]:
    """Who may hand which leads to whom: only leads the person can see (their own, their team's,
    or nobody's), and only to someone within that reach. Owners and admins reach everyone.
    Returns the filter for the leads they may move."""
    owners = await visible_owners(db, tenant_id, user_id, permissions)
    if owners is None:
        return []
    if new_owner is not None and new_owner not in owners:
        raise ApiError("forbidden", "That person is not in your team.", 403)
    return [or_(Lead.owner_id.in_(owners), Lead.owner_id.is_(None))]


async def record_assigned(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    previous: Mapping[int, int | None],
    new_owner: int | None,
    **extra: str | int | bool,
) -> None:
    """One "lead.assigned" row per lead that changed hands, naming the lead and who had it and
    has it now, so the lead's timeline, the customer's journey and the audit log can say it.
    Names are read once for the lot; the rows go in with one flush."""
    moved = {lead_id: was for lead_id, was in previous.items() if was != new_owner}
    people = {*moved.values(), new_owner} - {None}
    names = (
        dict(
            (await db.execute(select(User.id, User.name).where(User.id.in_(people)))).tuples().all()
        )
        if people
        else {}
    )
    db.add_all(
        AuditLog(
            action="lead.assigned",
            user_id=user_id,
            tenant_id=tenant_id,
            details={
                "lead_id": lead_id,
                "owner_id": new_owner or "",
                "to_name": names.get(new_owner, "") if new_owner else "",
                "from_owner_id": was or "",
                "from_name": names.get(was, "") if was else "",
                **extra,
            },
        )
        for lead_id, was in moved.items()
    )


def assigned_words(details: Mapping[str, Any]) -> str:
    """A "lead.assigned" row in words. Rows written before they named the people give a count."""
    to, was = details.get("to_name"), details.get("from_name")
    if to is None and was is None:
        return f"{details.get('leads', 1)} lead(s) assigned"
    if details.get("claimed"):
        return f"{to or 'Someone'} took it from the unassigned leads"
    if to and was:
        return f"Reassigned from {was} to {to}"
    return f"Assigned to {to}" if to else f"Unassigned (was with {was or 'nobody'})"


async def _hand_over(
    db: AsyncSession, tenant_id: int, previous: Mapping[int, int | None], new_owner: int | None
) -> None:
    """A lead's deal and its open tasks go with the lead to its new owner: every task that was
    the previous owner's, whoever made it (a person, an automation, the AI, a booking link).
    `previous` maps each lead to the owner it was taken from; a task given to someone else on
    purpose stays with them. A lead nobody owned hands over all its tasks: they sat with whoever
    made them only because there was no owner."""
    if not previous:
        return
    await db.execute(
        update(Deal)
        .where(Deal.tenant_id == tenant_id, Deal.lead_id.in_(list(previous)))
        .values(owner_id=new_owner)
    )
    if new_owner is None:
        return
    by_owner: dict[int | None, list[int]] = {}
    for lead_id, owner in previous.items():
        by_owner.setdefault(owner, []).append(lead_id)
    for owner, lead_ids in by_owner.items():
        await db.execute(
            update(Activity)
            .where(
                Activity.tenant_id == tenant_id,
                Activity.lead_id.in_(lead_ids),
                Activity.assigned_to == owner if owner is not None else true(),
                Activity.completed_at.is_(None),
                Activity.deleted_at.is_(None),
            )
            .values(assigned_to=new_owner)
        )


LEAD_SORTS = ("newest", "oldest", "follow_up", "last_activity", "name", "score")


def _score_column() -> Any:
    """The lead's stored score (crm/scoring.py), for sorting; unscored leads sort last."""
    from janus_api.crm.models import LeadScore

    return (
        select(LeadScore.score)
        .where(LeadScore.tenant_id == Lead.tenant_id, LeadScore.lead_id == Lead.id)
        .correlate(Lead)
        .scalar_subquery()
    )


def _lead_sort(sort: str | None) -> list[paging.SortKey]:
    """The lead list's order; every option ends with the id so it is total. By score only when
    the asker may see it (field access)."""
    sort = safe_sort(sort)
    if sort == "follow_up":
        return [paging.SortKey(Lead.next_follow_up_on), paging.SortKey(Lead.id)]
    if sort == "last_activity":
        return [
            paging.SortKey(Lead.last_activity_at, descending=True),
            paging.SortKey(Lead.id, descending=True),
        ]
    if sort == "name":
        return [paging.SortKey(func.lower(Contact.name)), paging.SortKey(Lead.id)]
    if sort == "oldest":
        return [paging.SortKey(Lead.id)]
    if sort == "score":
        return [
            paging.SortKey(_score_column(), descending=True),
            paging.SortKey(Lead.id, descending=True),
        ]
    return [paging.SortKey(Lead.id, descending=True)]


@dataclass(frozen=True)
class LeadFilters:
    """What a lead list is narrowed to; the same for the page, its total and its export."""

    search: str | None = None
    stage: str | None = None
    source: str | None = None
    owner_id: int | None = None
    unassigned: bool = False
    tag_id: int | None = None
    crm_id: int | None = None
    # has | none | overdue | due (overdue or due today)
    follow_up: str | None = None
    # Still new and nobody has called, messaged or written a note yet.
    not_contacted: bool = False
    # hot | warm | cold: the stored lead score's grade (crm/scoring.py).
    grade: str | None = None
    # Open, with no call, message or stage change for QUIET_DAYS (crm/overview.py quiet_lead_where).
    quiet: bool = False


def applied_lead_filters(f: LeadFilters) -> LeadFilters:
    """The filters as the list applies them. A grade filter would tell a lead score hidden from
    the asker (field access), so it is dropped; the export records what was really applied."""
    return f if f.grade is None or searchable("score") else replace(f, grade=None)


def not_contacted_where() -> list[Any]:
    """Still new, and nobody has called, messaged or written a note yet."""
    return [Lead.stage == "new", text("leads.first_touched_at IS NULL")]


def _lead_where(f: LeadFilters, today: date) -> list[Any]:
    f = applied_lead_filters(f)
    where: list[Any] = []
    if f.stage is not None:
        where.append(Lead.stage == f.stage)
    if f.source is not None:
        where.append(Lead.source == f.source)
    if f.owner_id is not None:
        where.append(Lead.owner_id == f.owner_id)
    if f.unassigned:
        where.append(Lead.owner_id.is_(None))
    if f.follow_up == "has":
        where.append(Lead.next_follow_up_on.is_not(None))
    elif f.follow_up == "none":
        where.append(Lead.next_follow_up_on.is_(None))
    elif f.follow_up == "overdue":
        where.append(Lead.next_follow_up_on < today)
    elif f.follow_up == "due":
        where.append(Lead.next_follow_up_on <= today)
    if f.follow_up in ("overdue", "due"):
        # Past follow-ups count only while the lead is still being worked.
        where.append(Lead.stage.in_(("new", "contacted", "qualified")))
    if f.not_contacted:
        where.extend(not_contacted_where())
    if f.quiet:
        from janus_api.crm.overview import quiet_lead_where

        where.extend(quiet_lead_where(today))
    if f.grade is not None:
        from janus_api.crm.models import LeadScore

        where.append(
            select(LeadScore.id)
            .where(
                LeadScore.tenant_id == Lead.tenant_id,
                LeadScore.lead_id == Lead.id,
                LeadScore.grade == f.grade,
            )
            .exists()
        )
    if f.tag_id is not None:
        from janus_api.crm.models import LeadTag

        where.append(
            select(LeadTag.tag_id)
            .where(
                LeadTag.tenant_id == Lead.tenant_id,
                LeadTag.lead_id == Lead.id,
                LeadTag.tag_id == f.tag_id,
            )
            .exists()
        )
    if f.search:
        pattern = f"%{f.search}%"
        # Match contact fields or any note written on this lead.
        note_match = (
            select(Activity.id)
            .where(
                Activity.tenant_id == Lead.tenant_id,
                Activity.lead_id == Lead.id,
                Activity.kind == "note",
                Activity.deleted_at.is_(None),
                text_like(task_text_column(Activity, "description"), pattern),
            )
            .exists()
        )
        where.append(
            text_like(Contact.name, pattern)
            | (Contact.phone_e164.ilike(phone_like(f.search)) if searchable("phone") else false())
            | (Contact.email.ilike(pattern) if searchable("email") else false())
            | text_like(Contact.company, pattern)
            | text_like(Lead.requirement, pattern)
            | note_match
        )
    return where


async def lead_query(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], f: LeadFilters
) -> Select[Any]:
    """Every lead this person may see that matches the filters, with its customer and owner."""
    # Whose leads and which workspaces this person may see; a workspace they may not see is a 404.
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions, f.crm_id)
    today = datetime.now(IST).date()
    return (
        select(Lead, Contact, User)
        .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
        .outerjoin(User, User.id == Lead.owner_id)
        .where(*scope.leads(), *_lead_where(f, today))
    )


async def count_leads(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], f: LeadFilters
) -> int:
    query = await lead_query(db, tenant_id, user_id, permissions, f)
    total = await db.scalar(
        select(func.count()).select_from(query.with_only_columns(Lead.id).subquery())
    )
    return int(total or 0)


async def list_leads(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    after_id: int,
    limit: int,
    lead_id: int | None = None,
    search: str | None = None,
    stage: str | None = None,
    source: str | None = None,
    owner_id: int | None = None,
    tag_id: int | None = None,
    crm_id: int | None = None,
    sort: str | None = None,
    filters: LeadFilters | None = None,
) -> list[LeadOut]:
    f = filters or LeadFilters(
        search=search,
        stage=stage,
        source=source,
        owner_id=owner_id,
        tag_id=tag_id,
        crm_id=crm_id,
    )
    query = await lead_query(db, tenant_id, user_id, permissions, f)
    keys = _lead_sort(sort)
    if after_id:
        # Continue after that row in this sort's order, so pages never repeat or skip.
        anchor = (
            await db.execute(
                select(*[k.column for k in keys])
                .select_from(Lead)
                .join(
                    Contact,
                    (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id),
                )
                .where(Lead.tenant_id == tenant_id, Lead.id == after_id)
            )
        ).first()
        if anchor is None:
            raise paging.missing_anchor()
        query = query.where(paging.after(keys, list(anchor)))
    if lead_id is not None:
        query = query.where(Lead.id == lead_id)
    rows = (await db.execute(query.order_by(*paging.order_by(keys)).limit(limit))).all()
    return await _lead_rows(db, tenant_id, rows)


async def _lead_rows(db: AsyncSession, tenant_id: int, rows: Any) -> list[LeadOut]:
    leads = [lead for lead, _contact, _owner in rows]
    contacts = {lead.id: contact for lead, contact, _owner in rows}
    owners_by_lead = {lead.id: owner for lead, _contact, owner in rows}
    deals = {
        lead_id: deal_id
        for lead_id, deal_id in (
            await db.execute(
                select(Deal.lead_id, Deal.id).where(
                    Deal.tenant_id == tenant_id, Deal.lead_id.in_([lead.id for lead in leads])
                )
            )
        ).all()
    }
    from janus_api.crm.scoring import stored_scores

    scores = await stored_scores(db, tenant_id, [lead.id for lead in leads])
    return [
        lead_out(lead, contacts[lead.id], owners_by_lead[lead.id]).model_copy(
            update={
                "dealId": str(deals[lead.id]) if lead.id in deals else None,
                "score": scores[lead.id][0] if lead.id in scores else None,
                "grade": scores[lead.id][1] if lead.id in scores else None,
            }
        )
        for lead in leads
    ]


async def get_lead(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    lead_id: int,
) -> LeadOut:
    leads = await list_leads(db, tenant_id, user_id, permissions, 0, 1, lead_id)
    if not leads:
        raise ApiError("not_found", "Lead not found.", 404)
    return leads[0]


async def update_lead(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    lead_id: int,
    data: schemas.LeadUpdate,
) -> LeadOut:
    owners = await visible_owners(db, tenant_id, user_id, permissions)
    query = select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id)
    if owners is not None:
        query = query.where(Lead.owner_id.in_(owners))
    lead = await db.scalar(query.with_for_update())
    if lead is None:
        raise ApiError("not_found", "Lead not found.", 404)
    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == lead.contact_id)
    )
    if contact is None:
        raise ApiError("not_found", "Contact not found.", 404)

    # A field the client did not send keeps its current value: changing the stage from a board or
    # a dropdown must not wipe the name, phone, requirement or its status.
    sent = data.model_fields_set
    raw_phone = data.phone if "phone" in sent else contact.phone_e164
    raw_email = data.email if "email" in sent else contact.email
    new_name = data.name if "name" in sent else (contact.name or "")
    new_company = data.company if "company" in sent else (contact.company or "")
    new_requirement = data.requirement if "requirement" in sent else (lead.requirement or "")
    new_requirement_status = (
        data.requirementStatus if "requirementStatus" in sent else lead.requirement_status
    )
    new_stage = data.stage if "stage" in sent else lead.stage
    if new_stage == "converted" and lead.stage != "converted":
        raise ApiError(
            "convert_with_deal", "A lead becomes converted when you create its deal.", 422
        )
    lost_category: str | None
    if "stage" in sent:
        lost_category, lost_reason = data.lostCategory, data.lostReason
    else:
        lost_category, lost_reason = lead.lost_category, lead.lost_reason or ""

    try:
        phone = normalize_phone(raw_phone)
    except ProcessingError as error:
        raise ApiError("invalid_phone", "Enter a valid phone number.", 422) from error
    email = str(raw_email).casefold() if raw_email else None
    if not phone and not email:
        raise ApiError("missing_contact_identity", "Add a phone number or email.", 422)
    if phone:
        conflict = await db.scalar(
            select(Contact.id).where(
                Contact.tenant_id == tenant_id,
                Contact.phone_e164 == phone,
                Contact.id != contact.id,
            )
        )
        if conflict is not None:
            raise ApiError(
                "contact_identity_conflict",
                "That phone number belongs to another contact.",
                409,
            )
    if email:
        conflict = await db.scalar(
            select(Contact.id).where(
                Contact.tenant_id == tenant_id,
                Contact.email == email,
                Contact.id != contact.id,
            )
        )
        if conflict is not None:
            raise ApiError(
                "contact_identity_conflict",
                "That email belongs to another contact.",
                409,
            )

    old_name = contact.name or ""
    old_phone = contact.phone_e164 or ""
    old_email = contact.email or ""
    old_company = contact.company or ""
    old_requirement = lead.requirement or ""
    old_stage = lead.stage

    if old_stage == "converted":
        raise ApiError(
            "lead_converted",
            "This lead was converted to a deal. Track progress on the deal instead.",
            409,
        )
    contact.name = new_name.strip()
    contact.phone_e164 = phone
    contact.email = email
    contact.company = new_company.strip()
    lead.requirement = new_requirement.strip()
    lead.requirement_status = new_requirement_status
    lead.stage = new_stage
    if new_stage == "lost":
        lead.next_follow_up_on = None
    lead.last_activity_at = now()
    set_lost(lead, new_stage, lost_category, lost_reason, lead.last_activity_at)
    await db.flush()
    if new_stage == "lost" and old_stage != "lost":
        from janus_api.crm.activities import close_follow_ups

        await close_follow_ups(
            db, tenant_id, lead_id=lead.id, deal_id=None, why="Lead lost.", by=user_id
        )
    changes: dict[str, str | int | bool] = {"lead_id": lead.id}
    if old_stage != lead.stage:
        changes["from_stage"] = old_stage
        changes["to_stage"] = lead.stage
    if old_name != contact.name:
        changes["from_name"] = old_name
        changes["to_name"] = contact.name or ""
    if old_phone != (contact.phone_e164 or ""):
        changes["from_phone"] = old_phone
        changes["to_phone"] = contact.phone_e164 or ""
    if old_email != (contact.email or ""):
        changes["from_email"] = old_email
        changes["to_email"] = contact.email or ""
    if old_company != (contact.company or ""):
        changes["from_company"] = old_company
        changes["to_company"] = contact.company or ""
    if old_requirement != (lead.requirement or ""):
        changes["from_requirement"] = old_requirement
        changes["to_requirement"] = lead.requirement or ""
    if lead.lost_category:
        changes["lost_category"] = lead.lost_category
    record(
        db,
        "lead.updated",
        user_id=user_id,
        tenant_id=tenant_id,
        details=changes,
    )
    await background.rescore_later(db, tenant_id, lead.id)
    if changes.keys() & {"from_name", "from_phone", "from_email", "from_company"}:
        await background.scan_duplicates_later(db, tenant_id)
    if len(changes) > 1:
        from janus_api.developers.outbound import emit

        await emit(db, tenant_id, "lead.updated", {"lead_id": lead.id})
    owner = await db.get(User, lead.owner_id) if lead.owner_id else None
    return lead_out(lead, contact, owner)


async def lead_events(
    db: AsyncSession,
    tenant_id: int,
    lead_id: int,
    limit: int = 50,
) -> list[schemas.LeadEvent]:
    rows = (
        await db.execute(
            select(AuditLog, User.name)
            .outerjoin(User, User.id == AuditLog.user_id)
            .where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.action.in_(
                    [
                        "lead.created",
                        "lead.updated",
                        "lead.captured",
                        "lead.assigned",
                        "activity.withdrawn",
                    ]
                ),
                AuditLog.details["lead_id"].astext == str(lead_id),
            )
            .order_by(AuditLog.id.desc())
            .limit(limit)
        )
    ).all()
    return [
        schemas.LeadEvent(
            id=str(row.id),
            action=row.action,
            userId=str(row.user_id) if row.user_id else None,
            userName=user_name or customer_named(row.details),
            details={k: str(v) if k == "lead_id" else v for k, v in row.details.items()},
            createdAt=row.created_at,
            summary=assigned_words(row.details) if row.action == "lead.assigned" else "",
        )
        for row, user_name in rows
    ]


async def _let_go_of_leads(db: AsyncSession, tenant_id: int, lead_ids: list[int]) -> None:
    """What hangs off leads about to be deleted. Calls, meetings and notes already done stay on the
    customer's history; open tasks (and anything tied to the lead alone) are withdrawn, still
    linked to the customer; documents filed on the lead and sequence enrolments go with it;
    workflow runs still waiting on it end, saying why."""
    from janus_api.crm.attachments import delete_on_records
    from janus_api.crm.custom_objects import unlink_targets
    from janus_api.crm.models import Activity
    from janus_api.crm.sequences_models import SequenceEnrollment

    if not lead_ids:
        return
    await unlink_targets(db, tenant_id, "lead", lead_ids)
    await delete_on_records(db, tenant_id, "lead", lead_ids)
    on_leads = (Activity.tenant_id == tenant_id, Activity.lead_id.in_(lead_ids))
    await db.execute(
        update(Activity)
        .where(
            *on_leads,
            Activity.deleted_at.is_(None),
            or_(
                Activity.completed_at.is_(None),
                (Activity.contact_id.is_(None) & Activity.deal_id.is_(None)),
            ),
        )
        .values(deleted_at=now())
        .execution_options(synchronize_session=False)
    )
    # Each keeps its customer, withdrawn ones too, so the customer's erasure still reaches it.
    customer = (
        select(Lead.contact_id)
        .where(Lead.tenant_id == tenant_id, Lead.id == Activity.lead_id)
        .scalar_subquery()
    )
    await db.execute(
        update(Activity)
        .where(*on_leads)
        .values(lead_id=None, contact_id=func.coalesce(Activity.contact_id, customer))
        .execution_options(synchronize_session=False)
    )
    await db.execute(
        delete(SequenceEnrollment)
        .where(SequenceEnrollment.tenant_id == tenant_id, SequenceEnrollment.lead_id.in_(lead_ids))
        .execution_options(synchronize_session=False)
    )
    await end_runs_about(db, tenant_id, "lead_id", lead_ids, "The lead was deleted.")


async def delete_lead(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    lead_id: int,
) -> None:
    owners = await visible_owners(db, tenant_id, user_id, permissions)
    query = select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id)
    if owners is not None:
        query = query.where(Lead.owner_id.in_(owners))
    lead = await db.scalar(query.with_for_update())
    if lead is None:
        raise ApiError("not_found", "Lead not found.", 404)
    if await db.scalar(select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead_id)):
        raise ApiError(
            "lead_has_deal",
            "This lead has a deal, so it stays with the deal's history and can't be deleted."
            " If it came to nothing, mark the deal as lost.",
            409,
        )
    await _let_go_of_leads(db, tenant_id, [lead_id])
    await db.delete(lead)
    record(
        db,
        "lead.deleted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"lead_id": lead_id},
    )


async def contact_seen(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str]
) -> ColumnElement[bool]:
    """Where a contact has a lead this person may see: one rule for the customers list, the
    customer page and everything on it (own or team leads, and the shared unassigned ones, in
    their workspaces). A customer whose leads were all deleted keeps its history; whoever sees
    every lead outside a workspace (Owner, Admin) still reaches it."""
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions)
    seen = select(Lead.id).where(Lead.contact_id == Contact.id, *scope.leads()).exists()
    if scope.owners is None and scope.include_no_crm:
        return or_(seen, ~select(Lead.id).where(Lead.contact_id == Contact.id).exists())
    return seen


async def get_contact(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
) -> ContactOut:
    seen = await contact_seen(db, tenant_id, user_id, permissions)
    contact = await db.scalar(
        select(Contact).where(Contact.id == contact_id, Contact.tenant_id == tenant_id, seen)
    )
    if contact is None:
        raise ApiError("not_found", "Contact not found.", 404)
    return _contact_out(contact, await _billing_account(db, contact))


async def update_contact(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
    data: schemas.ContactUpdate,
) -> ContactOut:
    seen = await contact_seen(db, tenant_id, user_id, permissions)
    contact = await db.scalar(
        select(Contact)
        .where(Contact.id == contact_id, Contact.tenant_id == tenant_id, seen)
        .with_for_update()
    )
    if contact is None:
        raise ApiError("not_found", "Contact not found.", 404)
    # Only what was sent changes; a field sent as null is cleared (GSTIN, terms, credit limit).
    sent = data.model_fields_set
    try:
        phone = normalize_phone(data.phone if "phone" in sent else contact.phone_e164)
    except ProcessingError as error:
        raise ApiError("invalid_phone", "Enter a valid phone number.", 422) from error
    raw_email = data.email if "email" in sent else contact.email
    email = str(raw_email).casefold() if raw_email else None
    if not phone and not email:
        raise ApiError("missing_contact_identity", "Add a phone number or email.", 422)
    if phone:
        conflict = await db.scalar(
            select(Contact.id).where(
                Contact.tenant_id == tenant_id,
                Contact.phone_e164 == phone,
                Contact.id != contact.id,
            )
        )
        if conflict is not None:
            raise ApiError(
                "contact_identity_conflict",
                "That phone number belongs to another contact.",
                409,
            )
    if email:
        conflict = await db.scalar(
            select(Contact.id).where(
                Contact.tenant_id == tenant_id,
                Contact.email == email,
                Contact.id != contact.id,
            )
        )
        if conflict is not None:
            raise ApiError(
                "contact_identity_conflict",
                "That email belongs to another contact.",
                409,
            )
    if "name" in sent:
        contact.name = data.name.strip()
    contact.phone_e164 = phone
    contact.email = email
    if sent & {"name", "phone", "email", "company"}:
        await background.scan_duplicates_later(db, tenant_id)
    if "company" in sent:
        contact.company = data.company.strip()
        from janus_api.crm.accounts import link_to_company

        await link_to_company(db, tenant_id, contact, user_id)
    # The billing profile is saved where it lives: on the company for its people (shared by all
    # of them), on the person only for an individual customer.
    from janus_api.crm.accounts import check_billing

    check_billing(data)
    account = await _billing_account(db, contact)
    if account is None and "gstin" in sent and (data.gstin or "").strip():
        raise ApiError(
            "gstin_needs_company",
            "A GSTIN belongs to a business. Add the company or trade name first, then the GSTIN.",
            422,
        )
    billing: Contact | CrmAccount = account if account is not None else contact
    billing_sent = sorted(
        f for f in ("paymentTerms", "creditLimit", "gstin", "placeOfSupply") if f in sent
    )
    if "paymentTerms" in sent:
        billing.payment_terms = (data.paymentTerms or "").strip() or None
    if "creditLimit" in sent:
        billing.credit_limit = data.creditLimit
    if "gstin" in sent:
        billing.gstin = (data.gstin or "").strip().upper() or None
    if "placeOfSupply" in sent:
        billing.place_of_supply = data.placeOfSupply or None
    if account is not None and billing_sent:
        account.updated_at = now()
    await db.flush()
    record(
        db,
        "contact.updated",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"contact_id": contact.id},
    )
    if account is not None and billing_sent:
        record(
            db,
            "account.updated",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"account_id": account.id, "fields": billing_sent, "via_contact": contact.id},
        )
    return _contact_out(contact, account)


async def update_contact_consent(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
    data: schemas.ContactConsentUpdate,
) -> ContactOut:
    seen = await contact_seen(db, tenant_id, user_id, permissions)
    contact = await db.scalar(
        select(Contact)
        .where(Contact.id == contact_id, Contact.tenant_id == tenant_id, seen)
        .with_for_update()
    )
    if contact is None:
        raise ApiError("not_found", "Contact not found.", 404)
    if data.doNotContact and (data.whatsappOptIn or data.emailOptIn):
        raise ApiError(
            "consent_conflict",
            "A contact cannot be opted in and suppressed at the same time.",
            422,
        )
    granting = (data.whatsappOptIn and not contact.whatsapp_opt_in) or (
        data.emailOptIn and not contact.email_opt_in
    )
    if granting and not (data.consentSource or "").strip():
        raise ApiError(
            "consent_source_required",
            "Say where the permission came from, such as the website form or a signed order.",
            422,
        )
    from janus_api.privacy import consent as consent_log

    note = (data.consentSource or "").strip()
    changes = [
        (purpose, "granted" if wanted else "withdrawn")
        for purpose, before, wanted in (
            ("whatsapp", contact.whatsapp_opt_in, data.whatsappOptIn),
            ("marketing_email", contact.email_opt_in, data.emailOptIn),
        )
        if before != wanted
    ]
    if data.doNotContact and not contact.do_not_contact:
        # "Do not contact" takes back every purpose, calls and SMS included.
        changes = [(p, "withdrawn") for p in consent_log.PURPOSES]
    for purpose, action in changes:
        await consent_log.record_many(
            db, contact, [purpose], action, "manual", user_id=user_id, note=note
        )
    contact.whatsapp_opt_in = data.whatsappOptIn
    contact.email_opt_in = data.emailOptIn
    contact.do_not_contact = data.doNotContact
    contact.consent_source = data.consentSource.strip() if data.consentSource else None
    contact.consent_updated_at = now()
    await db.flush()
    record(
        db,
        "contact.consent_updated",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "contact_id": contact.id,
            "whatsapp_opt_in": contact.whatsapp_opt_in,
            "email_opt_in": contact.email_opt_in,
            "do_not_contact": contact.do_not_contact,
            "source": contact.consent_source or "",
        },
    )
    return _contact_out(contact, await _billing_account(db, contact))


async def archive_contact(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
) -> None:
    contact = await _visible_contact(db, tenant_id, user_id, permissions, contact_id)
    if contact.archived_at:
        raise ApiError("already_archived", "This contact is already archived.", 409)
    contact.archived_at = now()
    contact.archived_by = user_id
    await db.flush()
    record(
        db,
        "contact.archived",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"contact_id": contact_id},
    )


async def restore_contact(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
) -> None:
    contact = await _visible_contact(
        db, tenant_id, user_id, permissions, contact_id, include_archived=True
    )
    if not contact.archived_at:
        raise ApiError("not_archived", "This contact is not archived.", 409)
    contact.archived_at = None
    contact.archived_by = None
    await db.flush()
    record(
        db,
        "contact.restored",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"contact_id": contact_id},
    )


async def delete_contact(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
) -> None:
    contact = await _visible_contact(
        db, tenant_id, user_id, permissions, contact_id, include_archived=True
    )
    has_leads = await db.scalar(
        select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.contact_id == contact_id)
    )
    if has_leads:
        raise ApiError(
            "contact_has_leads",
            "This customer still has leads. Delete those first, or archive the customer if a"
            " lead has a deal and has to stay.",
            409,
        )
    from janus_api.crm.attachments import delete_on_records
    from janus_api.crm.custom_objects import unlink_targets

    await unlink_targets(db, tenant_id, "customer", [contact_id])
    try:
        async with db.begin_nested():
            await delete_on_records(db, tenant_id, "contact", [contact_id])
            # Withdrawn tasks go with the customer; calls, meetings and notes kept on them stop it.
            await db.execute(
                delete(Activity).where(
                    Activity.tenant_id == tenant_id,
                    Activity.contact_id == contact_id,
                    Activity.deleted_at.is_not(None),
                )
            )
            await db.delete(contact)
            await db.flush()
    except IntegrityError as error:
        raise ApiError(
            "contact_has_history",
            "This customer's calls, chats or notes are kept on their record, so it can't be "
            "deleted. Archive the customer instead, or erase them under Privacy & DPDP.",
            409,
        ) from error
    record(
        db,
        "contact.deleted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"contact_id": contact_id},
    )


async def manual_connection(db: AsyncSession, tenant_id: int) -> SourceConnection:
    """The company's connection for leads typed in by hand, created when first needed."""
    connection = await db.scalar(
        select(SourceConnection).where(
            SourceConnection.tenant_id == tenant_id, SourceConnection.kind == "manual"
        )
    )
    if connection is None:
        connection = SourceConnection(
            tenant_id=tenant_id,
            name="Manual entry",
            description="Enquiries typed in by a person in Janus.",
            kind="manual",
            preset="manual",
            field_mapping=[],
            public_key=f"manual-{tenant_id}-{secrets.token_hex(8)}",
            status="connected",
        )
        db.add(connection)
        await db.flush()
    return connection


async def _duplicate_warning(
    db: AsyncSession,
    tenant_id: int,
    phone: str | None,
    email: str | None,
    typed: str,
    *,
    machine: bool = False,
) -> str | None:
    """What to tell someone adding a lead whose phone or email is an existing customer's: their
    open leads, or that they are already a customer (converted or lost), and that the name typed
    will become the customer's name. None for a new person. A machine (the public API) keeps the
    customer's name and has nobody to press "Add anyway", so it is refused only over open leads."""
    contact: Contact | None = None
    if phone:
        contact = await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.phone_e164 == phone)
        )
    if contact is None and email:
        contact = await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.email == email)
        )
    if contact is None:
        return None
    rows = (
        await db.execute(
            select(Lead.stage)
            .where(
                Lead.tenant_id == tenant_id,
                Lead.contact_id == contact.id,
                Lead.stage.not_in(("converted", "lost")),
            )
            .order_by(Lead.id.desc())
            .limit(3)
        )
    ).all()
    name = contact.name or "Unnamed"
    if rows:
        stages = ", ".join(f"{name} (stage: {row[0]})" for row in rows)
        said = f"This contact already has active leads: {stages}."
    elif machine:
        return None
    else:
        company = f" ({contact.company})" if contact.company else ""
        said = f"This is already a customer: {name}{company}."
    typed = typed.strip()
    if not machine and typed and typed.casefold() != name.casefold():
        said += f' Adding it renames the customer from "{name}" to "{typed}" everywhere.'
    return said + " Add anyway if this is a separate enquiry."


async def _refuse_others_customer(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: ManualLeadIn | schemas.CustomerIn,
) -> None:
    """Typing another rep's customer's phone or email does not join that customer: it would rename
    them and show their deals and notes. The person is told who has the customer instead."""
    owners = await visible_owners(db, tenant_id, user_id, permissions)
    if owners is None:
        return
    try:
        phone = normalize_phone(data.phone)
    except ProcessingError:
        phone = None
    email = str(data.email).casefold() if data.email else None
    same = [
        *([Contact.phone_e164 == phone] if phone else []),
        *([Contact.email == email] if email else []),
    ]
    if not same:
        return
    contact_ids = select(Contact.id).where(Contact.tenant_id == tenant_id, or_(*same))
    leads = select(Lead).where(Lead.tenant_id == tenant_id, Lead.contact_id.in_(contact_ids))
    if await db.scalar(leads.limit(1)) is None:
        return  # a customer with no leads yet belongs to nobody
    mine = leads.where(or_(Lead.owner_id.in_(owners), Lead.owner_id.is_(None)))
    if await db.scalar(mine.limit(1)) is not None:
        return
    holder = await db.scalar(
        select(User.name)
        .join(Lead, Lead.owner_id == User.id)
        .where(Lead.tenant_id == tenant_id, Lead.contact_id.in_(contact_ids))
        .order_by(Lead.id.desc())
        .limit(1)
    )
    raise ApiError(
        "customer_taken",
        f"This customer is already with {holder or 'a teammate'}. Ask them, or a manager, to add "
        "the new enquiry.",
        409,
    )


async def _starting_owner(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    owner_id: str | None,
    what: str,
) -> int:
    """Who a record typed in by hand belongs to: the person adding it, or someone in their team
    when a manager hands it on."""
    if not owner_id or int(owner_id) == user_id:
        return user_id
    if "leads:assign" not in permissions:
        raise ApiError("forbidden", f"Only managers add {what} for someone else.", 403)
    owners = await visible_owners(db, tenant_id, user_id, permissions)
    if owners is not None and int(owner_id) not in owners:
        raise ApiError("forbidden", "That person is not in your team.", 403)
    if not await active_member(db, tenant_id, int(owner_id)):
        raise ApiError("invalid_owner", "Choose someone who works in this company.", 422)
    return int(owner_id)


async def create_manual_lead(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: ManualLeadIn,
    idempotency_key: str,
    crm_id: int | None = None,
    source: str = "manual",
    source_label: str | None = None,
    *,
    machine: bool = False,
) -> tuple[LeadOut, bool]:
    """Creates a lead for the person who typed it in, once per key. Returns (lead, created).
    machine: sent by an integration (the public API), not typed: a returning customer's enquiry
    becomes a lead and keeps the customer's stored name and company (see `_duplicate_warning`)."""
    crm_id = await crm_access.crm_for_new(db, tenant_id, user_id, permissions, crm_id)
    connection = await manual_connection(db, tenant_id)
    fields = data.model_dump(mode="json", exclude={"skipDuplicateCheck", "ownerId"})
    owner = await _starting_owner(db, tenant_id, user_id, permissions, data.ownerId, "a lead")
    # Two saves at once wait for each other here, so the second sees the first's key and lead.
    await lock_leads(db, tenant_id)
    # Idempotency: an exact retry with the same key returns the earlier lead, no duplicate check.
    receipt, again = await keyed(db, tenant_id, connection.id, idempotency_key, fields)
    if again:
        replayed = await db.scalar(
            select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.receipt_id == receipt.id)
        )
        if replayed is None:
            raise ApiError("not_found", "Lead not found.", 404)
        return await get_lead(db, tenant_id, user_id, permissions, replayed), False
    await _refuse_others_customer(db, tenant_id, user_id, permissions, data)
    # Warn when a contact already has active leads, unless the user acknowledged it.
    if not data.skipDuplicateCheck:
        try:
            phone = normalize_phone(data.phone)
        except ProcessingError:
            phone = None
        email = str(data.email).casefold() if data.email else None
        warning = await _duplicate_warning(db, tenant_id, phone, email, data.name, machine=machine)
        if warning:
            raise ApiError("duplicate_contact_leads", warning, 409)
    try:
        _, lead_id, _ = await capture(
            db,
            tenant_id,
            receipt.id,
            fields,
            owner,
            source=source,
            actor_id=user_id,
            crm_id=crm_id,
            source_label=source_label,
            keep_names=machine,
        )
    except ProcessingError as error:
        raise ApiError(
            "invalid_lead", _LEAD_PROBLEMS.get(error.code, "Check the lead and try again."), 422
        ) from error
    return await get_lead(db, tenant_id, user_id, permissions, lead_id), True


_LEAD_PROBLEMS = {
    "missing_contact_identity": "Enter a mobile number or an email, so the lead can be reached.",
    "contact_identity_conflict": "Another contact already uses this mobile or email.",
    "invalid_contact_fields": "Check the lead's details.",
    "invalid_phone": "Enter a mobile number with its country code, such as +91 98111 22334.",
    "invalid_email": "Enter a valid email address, such as name@company.com.",
}


_BILLING_FIELDS = {
    "gstin": "gstin",
    "placeOfSupply": "place_of_supply",
    "paymentTerms": "payment_terms",
    "creditLimit": "credit_limit",
}


async def create_customer(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.CustomerIn,
    idempotency_key: str,
    crm_id: int | None = None,
) -> tuple[ContactOut, bool]:
    """A customer added by hand, once per key. Returns (customer, created).

    A customer in Janus is a person with a lead in a CRM: the lead says which CRM they are in and
    who looks after them. So this adds the person and one lead for them (typed in, "qualified":
    someone the team already deals with, not a fresh enquiry). A mobile number or email that is
    already a customer's is never joined silently: the person is told and can open that one.
    """
    crm_id = await crm_access.crm_for_new(db, tenant_id, user_id, permissions, crm_id)
    connection = await manual_connection(db, tenant_id)
    # The same manual-entry connection keeps typed-in leads' keys; a prefix keeps them apart.
    key = f"customer:{idempotency_key}"
    # Two saves at once wait for each other here, so the second sees the first's key and customer.
    await lock_leads(db, tenant_id)
    existing = await db.scalar(
        select(IngestReceipt).where(
            IngestReceipt.tenant_id == tenant_id,
            IngestReceipt.connection_id == connection.id,
            IngestReceipt.idempotency_key == key,
        )
    )
    if existing is not None:
        replayed = await db.scalar(
            select(Lead.contact_id).where(
                Lead.tenant_id == tenant_id, Lead.receipt_id == existing.id
            )
        )
        if replayed is None:
            raise ApiError("not_found", "Customer not found.", 404)
        return await get_contact(db, tenant_id, user_id, permissions, replayed), False
    owner = await _starting_owner(db, tenant_id, user_id, permissions, data.ownerId, "a customer")
    try:
        phone = normalize_phone(data.phone)
    except ProcessingError as error:
        raise ApiError("invalid_phone", _LEAD_PROBLEMS["invalid_phone"], 422) from error
    email = str(data.email).casefold() if data.email else None
    if not phone and not email:
        raise ApiError(
            "missing_contact_identity",
            "Add a mobile number or an email, so the customer can be reached.",
            422,
        )
    billing = {f: getattr(data, f) for f in _BILLING_FIELDS if getattr(data, f) is not None}
    if billing:
        from janus_api.crm.accounts import check_billing

        check_billing(schemas.ContactUpdate(**billing))
        if data.gstin and not data.company.strip():
            raise ApiError(
                "gstin_needs_company",
                "A GSTIN belongs to a business. Add the company or trade name first, "
                "then the GSTIN.",
                422,
            )
    tag_ids = sorted({int(t) for t in data.tagIds})
    if tag_ids:
        from janus_api.crm.models import CrmTag

        found = (
            await db.scalars(
                select(CrmTag.id).where(CrmTag.tenant_id == tenant_id, CrmTag.id.in_(tag_ids))
            )
        ).all()
        if len(found) != len(tag_ids):
            raise ApiError("not_found", "One of those tags no longer exists. Pick again.", 404)
    # Another rep's customer: say who has them, never show or join their record.
    await _refuse_others_customer(db, tenant_id, user_id, permissions, data)
    same = [
        *([Contact.phone_e164 == phone] if phone else []),
        *([Contact.email == email] if email else []),
    ]
    has_lead = select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.contact_id == Contact.id)
    match = await db.scalar(
        select(Contact)
        .where(Contact.tenant_id == tenant_id, or_(*same), has_lead.exists())
        .order_by(Contact.id)
        .limit(1)
    )
    if match is not None:
        how = "mobile number" if phone and match.phone_e164 == phone else "email"
        label = match.name or match.phone_e164 or match.email or "A customer"
        raise ApiError(
            "customer_exists",
            f"{label} already has this {how}. Open that customer instead of adding a copy.",
            409,
            detail={"contactId": str(match.id), "name": label},
        )
    fields = {"name": data.name, "phone": phone, "email": email, "company": data.company.strip()}
    payload = json.dumps(fields, sort_keys=True).encode()
    receipt = IngestReceipt(
        tenant_id=tenant_id,
        connection_id=connection.id,
        idempotency_key=key,
        payload_hash=hashlib.sha256(payload).hexdigest(),
        received_day=now().date(),
    )
    db.add(receipt)
    await db.flush()
    try:
        contact_id, _, _ = await capture(
            db,
            tenant_id,
            receipt.id,
            {k: v for k, v in fields.items() if v},
            owner,
            source="manual",
            actor_id=user_id,
            crm_id=crm_id,
            stage="qualified",
        )
    except ProcessingError as error:
        raise ApiError(
            "invalid_customer",
            _LEAD_PROBLEMS.get(error.code, "Check the customer's details and try again."),
            422,
        ) from error
    contact = await db.get(Contact, contact_id)
    if contact is None:
        raise ApiError("not_found", "Customer not found.", 404)
    if billing:
        # One GST profile per customer: the company's when they joined one Janus already knows
        # (whatever it already has is kept), else their own.
        account = await _billing_account(db, contact)
        target: Contact | CrmAccount = account if account is not None else contact
        for field, value in billing.items():
            column = _BILLING_FIELDS[field]
            if getattr(target, column) is None:
                setattr(target, column, value.upper() if field == "gstin" else value)
        await db.flush()
    from janus_api.crm import tags as tag_svc

    for tag_id in tag_ids:
        await tag_svc.tag_contact(db, tenant_id, user_id, contact_id, tag_id)
    record(
        db,
        "contact.created",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"contact_id": contact_id, "owner_id": owner},
    )
    return await get_contact(db, tenant_id, user_id, permissions, contact_id), True


# Stage ordering for the "furthest stage" aggregation in the customer list.
_STAGE_ORDER = {
    "lost": 0,
    "new": 1,
    "contacted": 2,
    "qualified": 3,
    "converted": 4,
    "won": 5,
}


async def list_customers(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    after_id: int,
    limit: int,
    query: str | None = None,
    filter_kind: str = "all",
    crm_id: int | None = None,
    owner_id: int | None = None,
    include_archived: bool = False,
    *,
    tag_id: int | None = None,
    has_deals: bool | None = None,
    unassigned: bool = False,
    sort: str | None = None,
    count_only: bool = False,
    price_book_id: int | None = None,
) -> Any:
    """Paged customer list with lead/deal summaries, respecting lead-owner visibility.
    With count_only, the number of customers matching instead (for "1–50 of 1,240")."""
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions, crm_id)

    # Stage rank for furthest-stage aggregation.
    stage_rank = case(
        *[(Lead.stage == stage, literal(rank)) for stage, rank in _STAGE_ORDER.items()],
        else_=literal(0),
    )

    # Base query: group by contact, aggregate leads.
    base = (
        select(
            Contact.id.label("contact_id"),
            Contact.name,
            Contact.phone_e164,
            Contact.email,
            Contact.company,
            func.count(Lead.id).label("lead_count"),
            func.count(Deal.id).label("deal_count"),
            func.coalesce(func.sum(Deal.amount), 0).label("deal_value"),
            # The stage of the customer's most recently updated deal (not the alphabetical max).
            func.array_agg(aggregate_order_by(Deal.stage, Deal.updated_at.desc()))[1].label(
                "deal_stage"
            ),
            func.max(stage_rank).label("max_stage_rank"),
            func.max(Lead.last_activity_at).label("last_activity_at"),
            func.min(Lead.next_follow_up_on).label("next_follow_up_on"),
            func.min(Lead.source).label("lead_source"),
        )
        .select_from(Lead)
        .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
        .outerjoin(
            Deal,
            (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id) & (Deal.stage != "lost"),
        )
        .where(*scope.leads())
    )
    if not include_archived:
        base = base.where(Contact.archived_at.is_(None))
    if owner_id is not None:
        base = base.where(Lead.owner_id == owner_id)
    if unassigned:
        base = base.where(Lead.owner_id.is_(None))
    if tag_id is not None:
        from janus_api.crm.models import ContactTag

        base = base.where(
            select(ContactTag.tag_id)
            .where(
                ContactTag.tenant_id == Contact.tenant_id,
                ContactTag.contact_id == Contact.id,
                ContactTag.tag_id == tag_id,
            )
            .exists()
        )
    if price_book_id is not None:
        from janus_api.crm.price_book_models import CrmPriceBookLink

        base = base.where(
            select(CrmPriceBookLink.id)
            .where(
                CrmPriceBookLink.tenant_id == Contact.tenant_id,
                CrmPriceBookLink.record_kind == "contact",
                CrmPriceBookLink.record_id == Contact.id,
                CrmPriceBookLink.price_book_id == price_book_id,
            )
            .exists()
        )

    # Text search across contact fields.
    if query:
        pattern = f"%{query}%"
        base = base.where(
            text_like(Contact.name, pattern)
            | (Contact.phone_e164.ilike(phone_like(query)) if searchable("phone") else false())
            | (Contact.email.ilike(pattern) if searchable("email") else false())
            | text_like(Contact.company, pattern)
        )

    base = base.group_by(Contact.id)

    # Filter.
    if filter_kind == "active":
        base = base.having(func.bool_or(Lead.stage.not_in(("converted", "lost"))))
    elif filter_kind == "won":
        # A lead whose deal was won stays "converted"; the win is on the deal.
        won_deal = (
            select(Deal.id)
            .where(Deal.tenant_id == Lead.tenant_id, Deal.lead_id == Lead.id, Deal.stage == "won")
            .exists()
        )
        base = base.having(func.bool_or(won_deal))
    elif filter_kind == "needs_attention":
        from datetime import UTC, datetime, timedelta

        cutoff = datetime.now(UTC) - timedelta(days=3)
        base = base.having(
            func.bool_or(
                (Lead.last_activity_at <= cutoff) & Lead.stage.not_in(("converted", "lost"))
            )
        )

    if has_deals is True:
        base = base.having(func.count(Deal.id) > 0)
    elif has_deals is False:
        base = base.having(func.count(Deal.id) == 0)

    sub = base.subquery()
    if count_only:
        return int(await db.scalar(select(func.count()).select_from(sub)) or 0)

    # Most recently active first unless asked otherwise; pages continue after the given customer
    # in that same order.
    keys = {
        "name": [paging.SortKey(func.lower(sub.c.name)), paging.SortKey(sub.c.contact_id)],
        "value": [
            paging.SortKey(sub.c.deal_value, descending=True),
            paging.SortKey(sub.c.contact_id),
        ],
        "follow_up": [paging.SortKey(sub.c.next_follow_up_on), paging.SortKey(sub.c.contact_id)],
    }.get(
        # By value only when the asker may see deal value (field access).
        safe_sort(sort) or "",
        [
            paging.SortKey(sub.c.last_activity_at, descending=True),
            paging.SortKey(sub.c.contact_id),
        ],
    )
    outer = select(sub)
    if after_id:
        # The filter on the grouping key is pushed into the aggregate, so only that one
        # customer's leads are summed again to find where the page continues.
        anchor = (
            await db.execute(select(*[k.column for k in keys]).where(sub.c.contact_id == after_id))
        ).first()
        if anchor is None:
            raise paging.missing_anchor()
        outer = outer.where(paging.after(keys, list(anchor)))
    outer = outer.order_by(*paging.order_by(keys)).limit(limit)
    rows = (await db.execute(outer)).all()

    # Reverse map stage rank to label.
    rank_to_stage = {v: k for k, v in _STAGE_ORDER.items()}

    # Resolve owner and tags for each contact.
    contact_ids = [row.contact_id for row in rows]

    from janus_api.crm import tags as tag_svc

    tags_map = await tag_svc.tags_for_contacts(db, tenant_id, contact_ids)
    from janus_api.crm import price_books

    book_map = await price_books.books_for_contacts(db, tenant_id, contact_ids)

    owner_info: dict[int, tuple[str | None, str | None]] = {}
    if contact_ids:
        # For each contact, find the latest lead's owner.
        latest_leads = (
            await db.execute(
                select(Lead.contact_id, Lead.owner_id, User.name)
                .outerjoin(User, User.id == Lead.owner_id)
                .where(
                    Lead.tenant_id == tenant_id,
                    Lead.contact_id.in_(contact_ids),
                )
                .distinct(Lead.contact_id)
                .order_by(Lead.contact_id, Lead.last_activity_at.desc())
            )
        ).all()
        for cid, oid, oname in latest_leads:
            owner_info[int(cid)] = (str(oid) if oid else None, oname)

    return [
        schemas.CustomerListRow(
            contactId=str(row.contact_id),
            name=row.name or row.phone_e164 or row.email or f"Customer #{row.contact_id}",
            phone=row.phone_e164,
            email=row.email,
            company=row.company or "",
            leadCount=int(row.lead_count),
            dealCount=int(row.deal_count),
            dealValue=format(row.deal_value, ".2f"),
            dealStage=row.deal_stage,
            stage=rank_to_stage.get(int(row.max_stage_rank), "new"),
            ownerId=owner_info.get(int(row.contact_id), (None, None))[0],
            ownerName=owner_info.get(int(row.contact_id), (None, None))[1],
            lastActivityAt=row.last_activity_at,
            nextFollowUpOn=row.next_follow_up_on,
            source=row.lead_source,
            tags=tags_map.get(int(row.contact_id), []),
            priceBookName=book_map.get(int(row.contact_id)),
        )
        for row in rows
    ]


_JOURNEY_ACTIONS = {
    "lead.captured": "Lead created",
    "lead.updated": "Stage changed",
    "lead.assigned": "Lead assigned",
    "lead.followed_up": "Follow-up logged",
    "lead.deleted": "Lead deleted",
    "deal.created": "Converted to deal",
    "deal.updated": "Deal updated",
    "deal.stage_changed": "Deal stage changed",
    "deal.won": "Deal won",
    "deal.lost": "Deal lost",
    "deal.reopened": "Deal reopened",
    "deal.amount_changed": "Deal amount changed",
    "deal.close_date_changed": "Close date changed",
    "activity.created": "Activity logged",
    "activity.completed": "Activity completed",
    "activity.withdrawn": "Follow-ups closed",
    "contact.updated": "Contact updated",
    "contact.consent_updated": "Consent updated",
    "contact.note_added": "Note added",
}


# One change to a deal writes a general row (deal.updated) and the specific ones (a stage move,
# then won or lost), all in one transaction. A history says each change once: the specific row.
_SAYS = {
    "deal.stage_changed": "stage",
    "deal.won": "stage",
    "deal.lost": "stage",
    "deal.reopened": "stage",
    "deal.amount_changed": "amount",
    "deal.close_date_changed": "expected_close_at",
}


_DECIDED = {"deal.won", "deal.lost", "deal.reopened"}


def said_elsewhere(rows: Sequence[AuditLog]) -> set[int]:
    """The ids of deal rows another row of the same change already says: a deal.updated whose
    changes the specific rows cover, and the stage move a win, loss or reopening names."""
    said: dict[tuple[str, object], set[str]] = {}
    for row in rows:
        if row.action in _SAYS:
            key = (str(row.details.get("deal_id")), row.created_at)
            said.setdefault(key, set()).add(row.action)
    gone: set[int] = set()
    for row in rows:
        actions = said.get((str(row.details.get("deal_id")), row.created_at), set())
        if row.action == "deal.stage_changed" and actions & _DECIDED:
            gone.add(row.id)
        elif row.action == "deal.updated":
            changed = {k[5:] for k in row.details if k.startswith("from_")}
            if changed and changed <= {_SAYS[a] for a in actions}:
                gone.add(row.id)
    return gone


def _day(value: object) -> str:
    """A date from an audit row as people read it: "10 Dec 2026"."""
    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value) or "—"
    return f"{day.day} {day.strftime('%b %Y')}"


def _journey_money(value: object) -> str:
    """A deal value from an audit row as people read it (₹85,000), so a role that cannot see
    Deal value has it scrubbed from the journey like any other written figure."""
    try:
        return inr_exact(rupees_to_paise(Decimal(str(value))))
    except (InvalidOperation, ValueError):
        return "—"


# The lead's own details a lead.updated row may hold changes of, besides its stage.
_LEAD_FIELDS = ("name", "phone", "email", "company", "requirement")


def _journey_detail(
    action: str, details: dict[str, Any], sources: dict[int, str] | None = None
) -> str:
    if action == "lead.captured":
        # lead.captured rows never carried the source; the lead itself has it.
        source = (sources or {}).get(details.get("lead_id") or 0) or details.get("source")
        if not source:
            return ""
        return f"Source: {_SOURCE_LABELS.get(source, source.replace('_', ' ').title())}"
    if action == "lead.updated":
        from_s = details.get("from_stage", "")
        to_s = details.get("to_stage", "")
        if from_s and to_s:
            return f"{from_s.replace('_', ' ').title()} → {to_s.replace('_', ' ').title()}"
        return ""
    if action == "deal.created":
        return f"{details.get('name', 'Deal')} · {details.get('stage', 'new')}"
    if action == "deal.updated":
        from_s = details.get("from_stage", "")
        to_s = details.get("to_stage", "")
        if from_s and to_s:
            return f"Deal: {from_s.replace('_', ' ').title()} → {to_s.replace('_', ' ').title()}"
        return f"Deal stage: {to_s or details.get('stage', '—')}"
    if action == "deal.stage_changed":
        from_stage = details.get("from", "—").replace("_", " ").title()
        to_stage = details.get("to", "—").replace("_", " ").title()
        return f"{from_stage} → {to_stage}"
    if action == "deal.won":
        return f"Amount: {_journey_money(details.get('amount'))}"
    if action == "deal.lost":
        reason: str = details.get("reason", "")
        return reason
    if action == "deal.reopened":
        return f"Reopened from {details.get('from', '—')}"
    if action == "deal.amount_changed":
        return f"{_journey_money(details.get('from'))} → {_journey_money(details.get('to'))}"
    if action == "deal.close_date_changed":
        return f"{_day(details.get('from', ''))} → {_day(details.get('to', ''))}"
    if action == "lead.assigned":
        return assigned_words(details)
    if action == "lead.followed_up":
        nxt = details.get("next", "")
        return f"Next follow-up: {_day(nxt)}" if nxt else "Follow-up recorded"
    if action == "activity.withdrawn":
        return f"{details.get('subjects', '')} ({details.get('why', '').rstrip('.')})"
    if action == "activity.created":
        kind = details.get("kind", "activity").title()
        subj = details.get("subject", "")
        what = f"{kind}: {subj}" if subj else kind
        return f"{what} (for {details['for']})" if details.get("for") else what
    return ""


def _journey_title(action: str, details: dict[str, Any]) -> str:
    if action == "activity.created":
        # Older rows carry no "done": an automation then logged only notes, a person logged it.
        done = details.get(
            "done", details.get("source") != "automation" or details.get("kind") == "note"
        )
        if details.get("source") == "automation":
            return "Logged by automation" if done else "Task scheduled by automation"
        if not done:
            return "Task scheduled"
    if action == "lead.updated" and not details.get("to_stage"):
        # Name, phone, email… changed without a stage change: say what changed.
        changed = [field for field in _LEAD_FIELDS if f"from_{field}" in details]
        if not changed:
            return "Lead updated"
        words = changed[0] if len(changed) == 1 else f"{', '.join(changed[:-1])} and {changed[-1]}"
        return f"{words[:1].upper()}{words[1:]} changed"
    return _JOURNEY_ACTIONS.get(action, action)


def _journey_by(
    action: str, details: dict[str, Any], user_id: int | None, user_name: str | None
) -> tuple[str | None, str | None]:
    """Who the journey credits: an automation's work is its own, not the person it runs as, and a
    customer's answer on a quote link is the customer's."""
    if action == "activity.created" and details.get("source") == "automation":
        return None, details.get("workflow") or "An automation"
    if customer := customer_named(details):
        return None, customer
    return (str(user_id) if user_id else None), user_name


async def contact_journey(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
    limit: int = 50,
) -> list[schemas.JourneyEvent]:
    contact = await _visible_contact(db, tenant_id, user_id, permissions, contact_id)
    sources: dict[int, str] = {
        int(lead_id): str(source)
        for lead_id, source in await db.execute(
            select(Lead.id, Lead.source).where(
                Lead.tenant_id == tenant_id, Lead.contact_id == contact.id
            )
        )
    }
    lead_ids = list(sources)
    deal_ids: Sequence[int] = []
    if lead_ids:
        deal_ids = (
            await db.scalars(
                select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id.in_(lead_ids))
            )
        ).all()
    all_entity_ids = [str(i) for i in lead_ids] + [str(i) for i in deal_ids]
    if not all_entity_ids:
        return []
    rows = (
        await db.execute(
            select(AuditLog, User.name)
            .outerjoin(User, User.id == AuditLog.user_id)
            .where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.action.in_(list(_JOURNEY_ACTIONS.keys())),
                (
                    AuditLog.details["lead_id"].astext.in_([str(i) for i in lead_ids])
                    | AuditLog.details["deal_id"].astext.in_([str(i) for i in deal_ids])
                    | AuditLog.details["contact_id"].astext.in_([str(contact.id)])
                ),
            )
            .order_by(AuditLog.created_at.asc())
            .limit(limit)
        )
    ).all()
    events = []
    gone = said_elsewhere([row for row, _ in rows])
    for row, user_name in rows:
        if row.id in gone:
            continue
        by_id, by_name = _journey_by(row.action, row.details, row.user_id, user_name)
        events.append(
            schemas.JourneyEvent(
                id=str(row.id),
                action=row.action,
                title=_journey_title(row.action, row.details),
                detail=_journey_detail(row.action, row.details, sources),
                userId=by_id,
                userName=by_name,
                createdAt=row.created_at,
            )
        )
    return events


async def contact_bulk_assign(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.ContactBulkAssignIn,
) -> schemas.BulkResult:
    from janus_api.org import overview as org

    contact_ids = [int(c) for c in data.contactIds if c.isdigit()]
    owner: User | None = None
    if data.ownerId is not None:
        if (
            not data.ownerId.isdigit()
            or await org.active_role(db, tenant_id, int(data.ownerId)) is None
        ):
            raise ApiError(
                "invalid_owner", "Choose someone who is an active member of this company.", 422
            )
        owner = await db.get(User, int(data.ownerId))
    reach = await _assignment_scope(
        db, tenant_id, user_id, permissions, owner.id if owner else None
    )
    leads = (
        await db.scalars(
            select(Lead)
            .where(Lead.tenant_id == tenant_id, Lead.contact_id.in_(contact_ids), *reach)
            .with_for_update()
        )
    ).all()
    from janus_api.crm import notifications

    await notifications.leads_assigned(db, tenant_id, user_id, owner.id if owner else None, leads)
    previous = {lead.id: lead.owner_id for lead in leads}
    for lead in leads:
        lead.owner_id = owner.id if owner else None
    await _hand_over(db, tenant_id, previous, owner.id if owner else None)
    await record_assigned(db, tenant_id, user_id, previous, owner.id if owner else None)
    await db.flush()
    return schemas.BulkResult(affected=len(leads))


async def contact_bulk_stage(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.ContactBulkStageIn,
) -> schemas.BulkResult:
    contact_ids = [int(c) for c in data.contactIds if c.isdigit()]
    leads = (
        await db.scalars(
            select(Lead)
            .where(
                Lead.tenant_id == tenant_id,
                Lead.contact_id.in_(contact_ids),
                Lead.stage.not_in(("converted", "lost"))
                if data.stage not in ("converted", "lost")
                else true(),
            )
            .with_for_update()
        )
    ).all()
    for lead in leads:
        old_stage = lead.stage
        lead.stage = data.stage
        lead.last_activity_at = now()
        if data.stage == "lost":
            lead.lost_category = data.lostCategory
            lead.lost_reason = data.lostReason or ""
            lead.lost_at = now()
            from janus_api.crm.activities import close_follow_ups

            await close_follow_ups(
                db, tenant_id, lead_id=lead.id, deal_id=None, why="Lead lost.", by=user_id
            )
        record(
            db,
            "lead.updated",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"lead_id": lead.id, "from_stage": old_stage, "to_stage": data.stage},
        )
    await db.flush()
    await background.rescore_later(db, tenant_id, [lead.id for lead in leads])
    return schemas.BulkResult(affected=len(leads))


async def _visible_lead(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], lead_id: int
) -> Lead:
    """The lead, if this person may see it; the same rule as the lead list."""
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions)
    query = select(Lead).where(*scope.leads(), Lead.id == lead_id)
    lead = await db.scalar(query)
    if lead is None:
        raise ApiError("not_found", "Lead not found.", 404)
    return lead


async def list_notes(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    lead_id: int,
    after_id: int = 0,
    limit: int = 50,
) -> list[schemas.NoteOut]:
    """The lead's notes, its deal's, and those on its customer as a whole (crm/notes.py)."""
    from janus_api.crm import notes as note_store

    lead = await _visible_lead(db, tenant_id, user_id, permissions, lead_id)
    deal_id = await note_store.deal_of_lead(db, tenant_id, lead.id)
    rows = await note_store.read(
        db,
        tenant_id,
        note_store.concerning(
            lead_ids=[lead.id],
            deal_ids=[deal_id] if deal_id else None,
            customer_of=[lead.contact_id],
        ),
        after_id=after_id,
        limit=limit,
    )
    return [note_out(note, name) for note, name in rows]


def note_out(note: Activity, author: str | None) -> schemas.NoteOut:
    from janus_api.crm import notes as note_store

    return schemas.NoteOut(
        id=str(note.id),
        body=note.description,
        author=author,
        nextFollowUpOn=note.follow_up_on,
        createdAt=note.created_at,
        about=note_store.about(note),
    )


async def note_of(db: AsyncSession, tenant_id: int, note_id: int) -> schemas.NoteOut:
    """A note already written, as add_note returned it (a retry of the same note)."""
    row = (
        await db.execute(
            select(Activity, User.name)
            .outerjoin(User, User.id == Activity.created_by)
            .where(Activity.tenant_id == tenant_id, Activity.id == note_id)
        )
    ).one()
    return note_out(row[0], row[1])


async def add_note(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    lead_id: int,
    data: schemas.NoteIn,
) -> schemas.NoteOut:
    """Writes down a follow-up: it counts as activity and sets when to follow up next."""
    from janus_api.crm import notes as note_store

    lead = await _visible_lead(db, tenant_id, user_id, permissions, lead_id)
    note = await note_store.write(
        db,
        tenant_id,
        user_id,
        body=data.body.strip(),
        contact_id=lead.contact_id,
        lead_id=lead.id,
        deal_id=await note_store.deal_of_lead(db, tenant_id, lead.id),
        crm_id=lead.crm_id,
        follow_up_on=data.nextFollowUpOn,
        subject="Follow-up note",
    )
    lead.last_activity_at = now()
    lead.next_follow_up_on = data.nextFollowUpOn
    # A new lead someone has spoken to has been contacted; later stages are left as they are.
    if lead.stage == "new":
        lead.stage = "contacted"
    await db.flush()
    record(
        db,
        "lead.followed_up",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"lead_id": lead.id, "next": str(data.nextFollowUpOn or "")},
    )
    # Writing a follow-up means the rep did follow up: the open follow-up task this replaces is
    # done. The calls and emails an automation or the AI planned to make contact are withdrawn,
    # not completed, so one note is one call in the figures and the lead's date is the one the rep
    # chose. Hand-made tasks stay open.
    from janus_api.crm.activities import _sync_lead_follow_up, close_follow_ups

    await close_follow_ups(
        db,
        tenant_id,
        lead_id=lead.id,
        deal_id=None,
        # A fixed reason: the note's own words stay on the note, not in the history.
        why="Followed up by note.",
        by=user_id,
        sources=("automation", "ai"),
        kinds=("call", "email"),
    )
    open_follow_ups = (
        await db.scalars(
            select(Activity).where(
                Activity.tenant_id == tenant_id,
                Activity.lead_id == lead.id,
                Activity.source == "follow_up",
                Activity.completed_at.is_(None),
                Activity.deleted_at.is_(None),
            )
        )
    ).all()
    for done in open_follow_ups:
        done.completed_at = now()
        done.completed_by = user_id
        done.outcome = done.outcome or "completed"
        done.outcome_note = note.description[:500]
    if data.nextFollowUpOn:
        from datetime import timedelta, timezone

        ist = timezone(timedelta(hours=5, minutes=30))
        due_dt = datetime.combine(
            data.nextFollowUpOn, datetime.min.time().replace(hour=10), tzinfo=ist
        )
        contact_name = ""
        if lead.contact_id:
            c = await db.scalar(
                select(Contact).where(Contact.id == lead.contact_id, Contact.tenant_id == tenant_id)
            )
            contact_name = (c.name if c else "") or ""
        a = Activity(
            tenant_id=tenant_id,
            kind="call",
            subject=f"Follow up with {contact_name or 'lead'}",
            description="",
            lead_id=lead.id,
            contact_id=lead.contact_id,
            owner_id=user_id,
            assigned_to=lead.owner_id or user_id,
            created_by=user_id,
            due_at=due_dt,
            all_day=True,
            source="follow_up",
            crm_id=lead.crm_id,
        )
        db.add(a)
        await db.flush()
    await _sync_lead_follow_up(db, tenant_id, lead.id)
    await background.rescore_later(db, tenant_id, lead.id)
    author = await db.get(User, user_id)
    return note_out(note, author.name if author else None)


async def assign_leads(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], data: schemas.AssignIn
) -> schemas.AssignOut:
    """Gives leads to an active member of the company, or takes them from their owner. The caller
    holds leads:assign; a manager moves only leads he can see, within his team."""
    from janus_api.org import overview as org

    ids = [int(item) for item in data.leadIds if item.isdigit()]
    if len(ids) != len(data.leadIds):
        raise ApiError("invalid_lead", "Choose the leads to assign.", 422)
    owner: User | None = None
    if data.ownerId is not None:
        if (
            not data.ownerId.isdigit()
            or await org.active_role(db, tenant_id, int(data.ownerId)) is None
        ):
            raise ApiError(
                "invalid_owner", "Choose someone who is an active member of this company.", 422
            )
        owner = await db.get(User, int(data.ownerId))
    reach = await _assignment_scope(
        db, tenant_id, user_id, permissions, owner.id if owner else None
    )
    leads = (
        await db.scalars(
            select(Lead)
            .where(Lead.tenant_id == tenant_id, Lead.id.in_(ids), *reach)
            .with_for_update()
        )
    ).all()
    if len(leads) != len(ids):
        raise ApiError("not_found", "One of these leads no longer exists.", 404)
    from janus_api.crm import notifications

    await notifications.leads_assigned(db, tenant_id, user_id, owner.id if owner else None, leads)
    previous = {lead.id: lead.owner_id for lead in leads}
    for lead in leads:
        lead.owner_id = owner.id if owner else None
    await _hand_over(db, tenant_id, previous, owner.id if owner else None)
    await record_assigned(db, tenant_id, user_id, previous, owner.id if owner else None)
    await db.flush()
    return schemas.AssignOut(assigned=len(leads), ownerName=owner.name if owner else None)


# ---------------------------------------------------------------------------
# Customer notes
# ---------------------------------------------------------------------------


async def _visible_contact(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
    *,
    include_archived: bool = False,
) -> Contact:
    """The contact, if this person may see at least one of its leads."""
    seen = await contact_seen(db, tenant_id, user_id, permissions)
    contact = await db.scalar(
        select(Contact).where(Contact.id == contact_id, Contact.tenant_id == tenant_id, seen)
    )
    if contact is None:
        raise ApiError("not_found", "Contact not found.", 404)
    return contact


async def _customer_records(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], contact_id: int
) -> tuple[list[int], list[int]]:
    """The customer's leads this person may see, and those leads' deals."""
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions)
    lead_ids = list(
        (
            await db.scalars(select(Lead.id).where(*scope.leads(), Lead.contact_id == contact_id))
        ).all()
    )
    deal_ids = (
        list(
            (
                await db.scalars(
                    select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id.in_(lead_ids))
                )
            ).all()
        )
        if lead_ids
        else []
    )
    return lead_ids, deal_ids


async def customer_note_rows(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
    after_id: int = 0,
    limit: int = 50,
) -> list[tuple[Activity, str | None]]:
    """Every note about this customer: on them, and on their leads and deals this person sees."""
    from janus_api.crm import notes as note_store

    contact = await _visible_contact(db, tenant_id, user_id, permissions, contact_id)
    lead_ids, deal_ids = await _customer_records(db, tenant_id, user_id, permissions, contact.id)
    return await note_store.read(
        db,
        tenant_id,
        note_store.concerning(lead_ids=lead_ids, deal_ids=deal_ids, customer_of=[contact.id]),
        after_id=after_id,
        limit=limit,
    )


def customer_note_out(note: Activity, author: str | None) -> schemas.CustomerNoteOut:
    from janus_api.crm import notes as note_store

    return schemas.CustomerNoteOut(
        id=str(note.id),
        body=note.description,
        author=author,
        createdAt=note.created_at,
        about=note_store.about(note),
        leadId=str(note.lead_id) if note.lead_id else None,
        dealId=str(note.deal_id) if note.deal_id else None,
        nextFollowUpOn=note.follow_up_on,
    )


async def list_customer_notes(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
    after_id: int = 0,
    limit: int = 50,
) -> list[schemas.CustomerNoteOut]:
    rows = await customer_note_rows(
        db, tenant_id, user_id, permissions, contact_id, after_id, limit
    )
    return [customer_note_out(note, name) for note, name in rows]


async def add_customer_note(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
    data: schemas.CustomerNoteIn,
) -> schemas.CustomerNoteOut:
    from janus_api.crm import notes as note_store

    contact = await _visible_contact(db, tenant_id, user_id, permissions, contact_id)
    note = await note_store.write(
        db, tenant_id, user_id, body=data.body.strip(), contact_id=contact.id
    )
    record(
        db,
        "contact.note_added",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"contact_id": contact.id, "note_id": note.id},
    )
    author = await db.get(User, user_id)
    return customer_note_out(note, author.name if author else None)


# ---------------------------------------------------------------------------
# Lead & contact detail (360-degree views)
# ---------------------------------------------------------------------------


async def lead_detail(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    lead_id: int,
) -> schemas.LeadDetailOut:
    from janus_api.crm import activities as act_svc
    from janus_api.crm import tags as tag_svc

    lead_out = await get_lead(db, tenant_id, user_id, permissions, lead_id)
    notes = await list_notes(db, tenant_id, user_id, permissions, lead_id, limit=50)
    # Everything this person may see on the record, not only their own.
    # Notes are listed above, so they are not repeated as activities.
    activities_list = [
        a
        for a in await act_svc.list_activities(
            db,
            tenant_id,
            user_id,
            permissions,
            scope="all",
            lead_id=lead_id,
            limit=50,
        )
        if a.kind != "note"
    ]
    tags_list = await tag_svc.tags_for_lead(db, tenant_id, lead_id)

    deal_out: schemas.DealOut | None = None
    deal = await db.scalar(select(Deal).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead_id))
    if deal:
        from janus_api.crm.deals import output as deal_output

        lead_row = await db.scalar(
            select(Lead).where(Lead.id == lead_id, Lead.tenant_id == tenant_id)
        )
        contact = (
            await db.scalar(
                select(Contact).where(
                    Contact.id == lead_row.contact_id, Contact.tenant_id == tenant_id
                )
            )
            if lead_row
            else None
        )
        owner = await db.get(User, lead_row.owner_id) if lead_row and lead_row.owner_id else None
        deal_out = deal_output(deal, lead_row, contact, owner) if lead_row and contact else None

    return schemas.LeadDetailOut(
        lead=lead_out,
        deal=deal_out,
        notes=notes,
        activities=activities_list,
        tags=tags_list,
    )


async def contact_detail(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    contact_id: int,
) -> schemas.ContactDetailOut:
    from decimal import Decimal

    from janus_api.crm import activities as act_svc
    from janus_api.crm import notes as note_store
    from janus_api.crm import tags as tag_svc

    contact = await _visible_contact(db, tenant_id, user_id, permissions, contact_id)
    contact_out = _contact_out(contact, await _billing_account(db, contact))

    leads_rows = (
        (
            await db.execute(
                select(Lead)
                .where(Lead.tenant_id == tenant_id, Lead.contact_id == contact_id)
                .order_by(Lead.created_at.desc())
            )
        )
        .scalars()
        .all()
    )

    total_deal_value = Decimal(0)
    open_deal_value = Decimal(0)
    lead_summaries: list[schemas.ContactLeadSummary] = []

    for lead in leads_rows:
        deal = await db.scalar(
            select(Deal).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead.id)
        )
        summary = schemas.ContactLeadSummary(
            id=str(lead.id),
            crmId=str(lead.crm_id),
            stage=lead.stage,
            source=lead.source,
            requirement=lead.requirement,
            requirementStatus=lead.requirement_status,
            createdAt=lead.created_at,
            dealId=str(deal.id) if deal else None,
            dealName=deal.name if deal else None,
            dealAmount=format(deal.amount, ".2f") if deal else None,
            dealStage=deal.stage if deal else None,
        )
        lead_summaries.append(summary)
        if deal:
            total_deal_value += deal.amount
            if deal.stage not in ("won", "lost"):
                open_deal_value += deal.amount

    # Notes written on the customer itself, then those on their leads and deals (one store).
    note_rows = await customer_note_rows(
        db, tenant_id, user_id, permissions, contact_id, limit=note_store.PAGE
    )
    notes = [
        customer_note_out(n, name)
        for n, name in note_rows
        if n.lead_id is None and n.deal_id is None
    ]
    lead_ids = [lead.id for lead in leads_rows]
    lead_of_deal: dict[int, int] = (
        {
            d_id: l_id
            for d_id, l_id in (
                await db.execute(
                    select(Deal.id, Deal.lead_id).where(
                        Deal.tenant_id == tenant_id, Deal.lead_id.in_(lead_ids)
                    )
                )
            ).all()
        }
        if lead_ids
        else {}
    )
    # Everything this person may see on the record, not only their own.
    # Notes are listed above, so they are not repeated as activities.
    activities_list = [
        a
        for a in await act_svc.list_activities(
            db,
            tenant_id,
            user_id,
            permissions,
            scope="all",
            contact_id=contact_id,
            limit=50,
        )
        if a.kind != "note"
    ]
    tags_list = await tag_svc.tags_for_contact(db, tenant_id, contact_id)

    lead_notes_out = [
        schemas.LeadNoteWithLead(
            id=str(n.id),
            leadId=str(n.lead_id or lead_of_deal.get(n.deal_id or 0) or ""),
            body=n.description,
            author=author_name,
            nextFollowUpOn=n.follow_up_on,
            createdAt=n.created_at,
            about="deal" if n.deal_id else "lead",
            dealId=str(n.deal_id) if n.deal_id else None,
        )
        for n, author_name in note_rows
        if n.lead_id is not None or n.deal_id is not None
    ]

    return schemas.ContactDetailOut(
        contact=contact_out,
        leads=lead_summaries,
        notes=notes,
        activities=activities_list,
        leadNotes=lead_notes_out,
        notesAfterId=str(note_rows[-1][0].id) if len(note_rows) == note_store.PAGE else None,
        tags=tags_list,
        totalDealValue=format(total_deal_value, ".2f"),
        openDealValue=format(open_deal_value, ".2f"),
    )


# ---------------------------------------------------------------------------
# Bulk operations
# ---------------------------------------------------------------------------


async def bulk_stage(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.BulkStageIn,
) -> schemas.BulkResult:
    if data.stage == "converted":
        raise ApiError(
            "convert_with_deal", "A lead becomes converted when you create its deal.", 422
        )
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions)
    ids = [int(x) for x in data.leadIds if x.isdigit()]
    query = select(Lead).where(*scope.leads(), Lead.id.in_(ids)).with_for_update()
    leads = [lead for lead in (await db.scalars(query)).all() if lead.stage != "converted"]
    for lead in leads:
        old_stage = lead.stage
        lead.stage = data.stage
        lead.last_activity_at = now()
        if data.stage == "lost":
            lead.next_follow_up_on = None
        set_lost(lead, data.stage, data.lostCategory, data.lostReason, lead.last_activity_at)
        if data.stage == "lost" and old_stage != "lost":
            from janus_api.crm.activities import close_follow_ups

            await close_follow_ups(
                db, tenant_id, lead_id=lead.id, deal_id=None, why="Lead lost.", by=user_id
            )
        record(
            db,
            "lead.updated",
            user_id=user_id,
            tenant_id=tenant_id,
            details={
                "lead_id": lead.id,
                "from_stage": old_stage,
                "to_stage": lead.stage,
            },
        )
    await db.flush()
    await background.rescore_later(db, tenant_id, [lead.id for lead in leads])
    return schemas.BulkResult(affected=len(leads))


async def bulk_delete(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.BulkDeleteIn,
) -> schemas.BulkResult:
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions)
    ids = [int(x) for x in data.leadIds if x.isdigit()]
    query = select(Lead).where(*scope.leads(), Lead.id.in_(ids)).with_for_update()
    if scope.owners is not None:
        # The shared pool can be claimed by anyone but deleted only by managers.
        query = query.where(Lead.owner_id.is_not(None))
    leads = (await db.scalars(query)).all()
    # Only delete leads without deals.
    with_deal = set(
        (
            await db.scalars(
                select(Deal.lead_id).where(
                    Deal.tenant_id == tenant_id, Deal.lead_id.in_([lead.id for lead in leads])
                )
            )
        ).all()
    )
    gone = [lead.id for lead in leads if lead.id not in with_deal]
    await _let_go_of_leads(db, tenant_id, gone)
    for lead in leads:
        if lead.id in gone:
            await db.delete(lead)
    deleted = len(gone)
    await db.flush()
    record(
        db,
        "lead.bulk_deleted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"count": deleted},
    )
    return schemas.BulkResult(affected=deleted)


ACTIVE_LEAD = ("converted", "lost")


async def lead_summary(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    f: LeadFilters,
) -> schemas.LeadSummaryOut:
    """Header counts over every lead this person may see that matches the filters, in the
    company's day."""
    from janus_api.core import calendar as cal
    from janus_api.org.overview import company_calendar

    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions, f.crm_id)
    today = cal.today_in((await company_calendar(db, tenant_id)).timezone)
    active = Lead.stage.not_in(ACTIVE_LEAD)
    row = (
        await db.execute(
            select(
                func.count(Lead.id),
                func.count(Lead.id).filter(Lead.stage == "new"),
                func.count(Lead.id).filter(active),
                func.count(Lead.id).filter(Lead.stage.in_(("qualified", "converted"))),
                func.count(Lead.id).filter(Lead.stage == "converted"),
                func.count(Lead.id).filter(Lead.stage == "lost"),
                func.count(Lead.id).filter(active, Lead.next_follow_up_on < today),
                func.count(Lead.id).filter(active, Lead.next_follow_up_on == today),
                func.count(Lead.id).filter(active, Lead.owner_id.is_(None)),
            )
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(*scope.leads(), *_lead_where(f, today))
        )
    ).one()
    total, new, act, qualified, converted, lost, overdue, due_today, unassigned = (
        int(v or 0) for v in row
    )
    return schemas.LeadSummaryOut(
        total=total,
        new=new,
        active=act,
        qualified=qualified,
        converted=converted,
        lost=lost,
        overdue=overdue,
        dueToday=due_today,
        unassigned=unassigned,
        qualifyRate=round(qualified / total * 100) if total else 0,
        conversionRate=round(converted / total * 100) if total else 0,
    )


async def customer_summary(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], crm_id: int | None
) -> schemas.CustomerSummaryOut:
    """Header counts over every customer this person may see: one row per customer, then totals."""
    from datetime import UTC, datetime

    from janus_api.core import calendar as cal
    from janus_api.org.overview import company_calendar

    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions, crm_id)
    today = cal.today_in((await company_calendar(db, tenant_id)).timezone)
    quiet_before = datetime.now(UTC) - timedelta(days=3)
    active = Lead.stage.not_in(ACTIVE_LEAD)
    open_deal: ColumnElement[bool] = Deal.stage.not_in(("won", "lost"))
    left_out: ColumnElement[bool] = false()
    if scope.owners is not None and "leads:assign" not in permissions:
        # A rep's pipeline is the deals credited to them, as on the Overview and in Analytics; the
        # unassigned pool counts only for people who hand leads out. The card says what it leaves
        # out, so it still ties to the rows under it.
        credited = func.coalesce(Deal.owner_id, Lead.owner_id)
        left_out = open_deal & credited.is_(None)
        open_deal = open_deal & credited.in_(scope.owners)
    per_customer = (
        select(
            Lead.contact_id.label("contact_id"),
            (func.bool_or(active) | func.bool_or(open_deal).is_(True)).label("active"),
            func.bool_or(active & (Lead.next_follow_up_on < today)).label("overdue"),
            func.bool_or(active & (Lead.next_follow_up_on == today)).label("due_today"),
            func.count(Deal.id).filter(open_deal).label("open_deals"),
            func.coalesce(func.sum(Deal.amount).filter(open_deal), 0).label("open_value"),
            func.bool_or(active & (Lead.last_activity_at <= quiet_before)).label("quiet"),
            func.bool_or(active & Lead.owner_id.is_(None)).label("unassigned"),
            func.count(Deal.id).filter(left_out).label("left_out"),
            func.coalesce(func.sum(Deal.amount).filter(left_out), 0).label("left_out_value"),
        )
        .select_from(Lead)
        .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
        .outerjoin(Deal, (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id))
        .where(*scope.leads(), Contact.archived_at.is_(None))
        .group_by(Lead.contact_id)
    ).subquery()
    c = per_customer.c
    row = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(c.active.is_(True)),
                func.count().filter(c.overdue.is_(True)),
                func.count().filter(c.due_today.is_(True)),
                func.coalesce(func.sum(c.open_deals), 0),
                func.coalesce(func.sum(c.open_value), 0),
                func.count().filter(c.quiet.is_(True)),
                func.count().filter(c.unassigned.is_(True)),
                func.coalesce(func.sum(c.left_out), 0),
                func.coalesce(func.sum(c.left_out_value), 0),
            )
        )
    ).one()
    return schemas.CustomerSummaryOut(
        total=int(row[0]),
        active=int(row[1]),
        overdueFollowUps=int(row[2]),
        dueToday=int(row[3]),
        openDeals=int(row[4]),
        openDealValue=format(Decimal(row[5]), ".2f"),
        needsAttention=int(row[6]),
        unassigned=int(row[7]),
        unassignedDeals=int(row[8]),
        unassignedDealValue=format(Decimal(row[9]), ".2f"),
    )


async def claim_lead(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], lead_id: int
) -> LeadOut:
    """Take an unassigned lead. The first person to claim it gets it; anyone after is told so."""
    lead = await _visible_lead(db, tenant_id, user_id, permissions, lead_id)
    claimed = await db.scalar(
        update(Lead)
        .where(Lead.tenant_id == tenant_id, Lead.id == lead.id, Lead.owner_id.is_(None))
        .values(owner_id=user_id)
        .returning(Lead.id)
    )
    if claimed is None:
        raise ApiError("already_claimed", "Someone has already taken this lead.", 409)
    await _hand_over(db, tenant_id, {lead.id: None}, user_id)
    await record_assigned(db, tenant_id, user_id, {lead.id: None}, user_id, claimed=True)
    return await get_lead(db, tenant_id, user_id, permissions, lead.id)


async def ensure_default_crm(db: AsyncSession, tenant_id: int, user_id: int) -> int:
    """The company's default CRM workspace, made when it has none, for a new company."""
    from janus_api.crm import crm_workspace

    return await crm_workspace.ensure_default_crm(db, tenant_id, user_id)
