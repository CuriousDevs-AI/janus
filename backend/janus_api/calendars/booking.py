"""Booking links: a public page where a customer picks a time with a person (or the next free
person of a team) and Janus does the rest.

The team side (signed in, CRM & Sales): each person may make their own pages (leads:write); a team
page with several people taking turns, or a page for someone else, needs leads:assign. A page
lists durations, working hours in its timezone (the company's by default), buffers, the minimum
notice, how far ahead people may book, which questions it asks and where the meeting happens.

The customer side (no account): booking_page_tenant() finds the company by the page's short slug,
then every query runs under that company's row-level security. Open times are the working hours
minus the person's Janus to-dos, meetings and calls and, when they connected a calendar, its busy
times (calendars/sync.py). Booking adds or joins a lead (the same customer is found by phone or
email), puts a meeting on the person's to-dos (and in their calendar), tells them, and confirms
to the customer by email (and WhatsApp, only through an approved template when the company has a
number connected and the customer ticked the box). The confirmation carries a signed link to
reschedule or cancel. The form refuses robots (a hidden field, a minimum time on the page) and
limits each address to 5 tries an hour per page, and each page to 60 tries an hour.
"""

import hashlib
import hmac
import re
import secrets
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import BigInteger, any_, delete, func, literal, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.backup import sandbox
from janus_api.calendars import service as calendar
from janus_api.calendars import slots as slot_rules
from janus_api.calendars.models import (
    Booking,
    BookingAttempt,
    BookingPage,
    CalendarBusy,
    CalendarConnection,
)
from janus_api.core import email as mailer
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError, ProcessingError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm import crm_access, notifications
from janus_api.crm.models import Activity, Contact, Lead
from janus_api.org.models import Tenant
from janus_api.org.service import active_member

QuestionMode = Literal["required", "optional", "off"]
Location = Literal["phone", "meet", "office"]
RESERVED = {"manage", "book", "booking", "admin", "janus", "help"}
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{3,39}$")
ATTEMPTS_PER_IP_HOUR = 5
ATTEMPTS_PER_PAGE_HOUR = 60
READS_PER_PAGE_HOUR = 600
MIN_FORM_MS = 2500
DEFAULT_TASK_MINUTES = 30
_NOT_FOUND = ("booking_page_not_found", "This booking link is not valid or was turned off.", 404)
_MANAGE_NOT_FOUND = ("booking_not_found", "This booking link is not valid.", 404)


# ── Schemas ──────────────────────────────────────────────────────────────────────────────────


class Questions(BaseModel):
    email: QuestionMode = "optional"
    requirement: QuestionMode = "optional"


class BookingPageIn(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    slug: str | None = Field(default=None, max_length=40)
    description: str = Field(default="", max_length=1000)
    durations: list[int] = Field(default_factory=lambda: [30], min_length=1, max_length=4)
    timezone: str | None = Field(default=None, max_length=60)
    workingHours: dict[str, Any] = Field(default_factory=lambda: dict(slot_rules.DEFAULT_HOURS))
    bufferBefore: int = Field(default=0, ge=0, le=120)
    bufferAfter: int = Field(default=0, ge=0, le=120)
    minNoticeMinutes: int = Field(default=120, ge=0, le=20160)
    maxDaysAhead: int = Field(default=30, ge=1, le=90)
    questions: Questions = Field(default_factory=Questions)
    locationKind: Location = "phone"
    locationDetail: str = Field(default="", max_length=500)
    ownerId: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    teamMemberIds: list[str] = Field(default_factory=list, max_length=20)
    crmId: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    whatsappTemplateId: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    active: bool = True

    @field_validator("durations")
    @classmethod
    def _durations(cls, value: list[int]) -> list[int]:
        if any(d < 10 or d > 240 for d in value):
            raise ValueError("Each length is between 10 and 240 minutes.")
        return sorted(set(value))

    @field_validator("teamMemberIds")
    @classmethod
    def _members(cls, value: list[str]) -> list[str]:
        if any(not v.isdigit() for v in value):
            raise ValueError("Pick people from the list.")
        return list(dict.fromkeys(value))


class PersonOut(BaseModel):
    id: str
    name: str


class BookingPageOut(BaseModel):
    id: str
    slug: str
    url: str
    title: str
    description: str
    durations: list[int]
    timezone: str
    workingHours: dict[str, list[list[str]]]
    bufferBefore: int
    bufferAfter: int
    minNoticeMinutes: int
    maxDaysAhead: int
    questions: Questions
    locationKind: str
    locationDetail: str
    owner: PersonOut
    teamMembers: list[PersonOut]
    crmId: str | None
    whatsappTemplateId: str | None
    active: bool
    upcoming: int
    createdAt: datetime


class BookingOut(BaseModel):
    id: str
    pageId: str
    pageTitle: str
    name: str
    phone: str | None
    email: str | None
    requirement: str
    startsAt: datetime
    endsAt: datetime
    status: str
    assignedTo: PersonOut
    leadId: str | None
    activityId: str | None
    emailStatus: str
    whatsappStatus: str
    createdAt: datetime


class PublicPageOut(BaseModel):
    company: str
    title: str
    description: str
    host: str
    durations: list[int]
    timezone: str
    locationKind: str
    locationLabel: str
    questions: Questions
    maxDaysAhead: int
    whatsappOffered: bool


class SlotDay(BaseModel):
    date: date
    slots: list[datetime]


class SlotsOut(BaseModel):
    timezone: str
    duration: int
    lastDay: date
    days: list[SlotDay]


class BookIn(BaseModel):
    start: datetime
    duration: int = Field(ge=10, le=240)
    name: str = Field(min_length=2, max_length=160)
    phone: str = Field(min_length=6, max_length=24)
    email: EmailStr | None = None
    requirement: str = Field(default="", max_length=2000)
    whatsappOptIn: bool = False
    # Robots fill every field; people never see this one.
    website: str = Field(default="", max_length=200)
    elapsedMs: int = Field(default=0, ge=0)

    @field_validator("email", mode="before")
    @classmethod
    def _blank(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value


class RescheduleIn(BaseModel):
    start: datetime


class CancelIn(BaseModel):
    reason: str = Field(default="", max_length=500)


class ManageOut(BaseModel):
    company: str
    title: str
    slug: str
    host: str
    name: str
    startsAt: datetime
    endsAt: datetime
    duration: int
    timezone: str
    status: str
    location: str
    canChange: bool


class BookedOut(ManageOut):
    manageUrl: str


# ── Helpers ──────────────────────────────────────────────────────────────────────────────────


def _sign(purpose: str, nonce: str) -> str:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    return hmac.new(secret, f"janus-{purpose}:{nonce}".encode(), hashlib.sha256).hexdigest()[:20]


def _manage_token() -> tuple[str, str]:
    nonce = secrets.token_urlsafe(18).replace("-", "x").replace("_", "y")
    token = f"{nonce}-{_sign('booking', nonce)}"
    return token, hashlib.sha256(token.encode()).hexdigest()


def manage_hash(token: str) -> str | None:
    """The stored fingerprint of a Janus-signed manage token; None for anything else."""
    nonce, _, signature = token.partition("-")
    if not (20 <= len(nonce) <= 40) or not hmac.compare_digest(signature, _sign("booking", nonce)):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


def _ip_hash(ip: str) -> str:
    return hashlib.sha256(f"{_sign('booking-ip', ip)}:{ip}".encode()).hexdigest()


def page_url(slug: str) -> str:
    return f"{get_settings().frontend_url.rstrip('/')}/b/{slug}"


def manage_url(token: str) -> str:
    return f"{get_settings().frontend_url.rstrip('/')}/b/m/{token}"


def _zone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ApiError("validation_error", "Pick a timezone from the list.", 422) from error
    return value


def _slugify(title: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")[:24].strip("-") or "meet"
    return f"{base}-{secrets.token_hex(2)}"


def _when(start: datetime, tz: str) -> str:
    """'Tue, 2 Dec 2026, 3:30 PM' in the page's timezone (Indian date order)."""
    local = start.astimezone(ZoneInfo(tz))
    label = "IST" if tz in ("Asia/Kolkata", "Asia/Calcutta") else tz
    return f"{local.strftime('%a, %-d %b %Y, %-I:%M %p')} {label}"


def _rules(page: BookingPage, duration: int) -> slot_rules.Rules:
    return slot_rules.Rules(
        timezone=page.timezone,
        working_hours=page.working_hours,
        duration=duration,
        buffer_before=page.buffer_before,
        buffer_after=page.buffer_after,
        min_notice_minutes=page.min_notice_minutes,
        max_days_ahead=page.max_days_ahead,
    )


def _members(page: BookingPage) -> list[int]:
    return [int(m) for m in page.team_member_ids] or [page.owner_id]


async def _names(db: AsyncSession, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = (await db.execute(select(User.id, User.name).where(User.id.in_(ids)))).all()
    return {int(i): n for i, n in rows}


async def busy_for(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    start: datetime,
    end: datetime,
    *,
    skip_activity: int | None = None,
) -> list[slot_rules.Interval]:
    """What already fills a person's time: their Janus to-dos, meetings and calls with a time,
    and the busy times of their connected calendar."""
    rows = (
        await db.execute(
            select(Activity.id, Activity.due_at, Activity.duration_seconds).where(
                Activity.tenant_id == tenant_id,
                Activity.assigned_to == user_id,
                Activity.deleted_at.is_(None),
                Activity.all_day.is_(False),
                Activity.kind != "note",
                Activity.due_at.is_not(None),
                Activity.due_at < end,
                Activity.due_at > start - timedelta(days=1),
            )
        )
    ).all()
    busy: list[slot_rules.Interval] = []
    for activity_id, due, seconds in rows:
        if activity_id == skip_activity:
            continue
        minutes = max(5, (seconds or DEFAULT_TASK_MINUTES * 60) // 60)
        busy.append((due, due + timedelta(minutes=minutes)))
    calendar_rows = (
        await db.execute(
            select(CalendarBusy.starts_at, CalendarBusy.ends_at)
            .join(CalendarConnection, CalendarConnection.id == CalendarBusy.connection_id)
            .where(
                CalendarBusy.tenant_id == tenant_id,
                CalendarConnection.tenant_id == tenant_id,
                CalendarConnection.user_id == user_id,
                CalendarConnection.status == "connected",
                CalendarBusy.starts_at < end,
                CalendarBusy.ends_at > start,
            )
        )
    ).all()
    busy += [(s, e) for s, e in calendar_rows]
    return busy


# ── The team side ────────────────────────────────────────────────────────────────────────────


def _manages(actor: Actor) -> bool:
    return "leads:assign" in actor.permissions


async def _page(db: AsyncSession, actor: Actor, page_id: int, *, write: bool) -> BookingPage:
    page = await db.scalar(
        select(BookingPage).where(
            BookingPage.tenant_id == actor.session.tenant_id,
            BookingPage.id == page_id,
            BookingPage.archived_at.is_(None),
        )
    )
    if page is None:
        raise ApiError("not_found", "Booking link not found.", 404)
    mine = page.owner_id == actor.user.id or actor.user.id in [int(m) for m in page.team_member_ids]
    if write and page.owner_id != actor.user.id and not _manages(actor):
        raise ApiError("forbidden", "Only its owner or a manager can change this link.", 403)
    if not write and not mine and not _manages(actor) and "leads:read_all" not in actor.permissions:
        raise ApiError("not_found", "Booking link not found.", 404)
    return page


async def _out(db: AsyncSession, page: BookingPage) -> BookingPageOut:
    team = [int(m) for m in page.team_member_ids]
    names = await _names(db, [page.owner_id, *team])
    upcoming = await db.scalar(
        select(func.count())
        .select_from(Booking)
        .where(
            Booking.tenant_id == page.tenant_id,
            Booking.page_id == page.id,
            Booking.status == "confirmed",
            Booking.starts_at >= now(),
        )
    )
    return BookingPageOut(
        id=str(page.id),
        slug=page.slug,
        url=page_url(page.slug),
        title=page.title,
        description=page.description,
        durations=list(page.durations),
        timezone=page.timezone,
        workingHours=page.working_hours,
        bufferBefore=page.buffer_before,
        bufferAfter=page.buffer_after,
        minNoticeMinutes=page.min_notice_minutes,
        maxDaysAhead=page.max_days_ahead,
        questions=Questions.model_validate(page.questions or {}),
        locationKind=page.location_kind,
        locationDetail=page.location_detail,
        owner=PersonOut(id=str(page.owner_id), name=names.get(page.owner_id, "")),
        teamMembers=[PersonOut(id=str(m), name=names.get(m, "")) for m in team],
        crmId=str(page.crm_id) if page.crm_id else None,
        whatsappTemplateId=str(page.whatsapp_template_id) if page.whatsapp_template_id else None,
        active=page.active,
        upcoming=int(upcoming or 0),
        createdAt=page.created_at,
    )


async def list_pages(db: AsyncSession, actor: Actor) -> list[BookingPageOut]:
    query = select(BookingPage).where(
        BookingPage.tenant_id == actor.session.tenant_id, BookingPage.archived_at.is_(None)
    )
    if not (_manages(actor) or "leads:read_all" in actor.permissions):
        query = query.where(
            (BookingPage.owner_id == actor.user.id)
            | (literal(actor.user.id, BigInteger) == any_(BookingPage.team_member_ids))
        )
    pages = (await db.scalars(query.order_by(BookingPage.id.desc()).limit(200))).all()
    return [await _out(db, p) for p in pages]


async def get_page(db: AsyncSession, actor: Actor, page_id: int) -> BookingPageOut:
    return await _out(db, await _page(db, actor, page_id, write=False))


async def _apply(db: AsyncSession, actor: Actor, page: BookingPage, data: BookingPageIn) -> None:
    tenant_id = actor.session.tenant_id
    owner = int(data.ownerId) if data.ownerId else (page.owner_id or actor.user.id)
    team = [int(m) for m in data.teamMemberIds]
    if (owner != actor.user.id or team) and not _manages(actor):
        raise ApiError(
            "forbidden", "Only a manager can make a link for someone else or for a team.", 403
        )
    for person in {owner, *team}:
        if not await active_member(db, tenant_id, person):
            raise ApiError("validation_error", "Pick people who are active in the company.", 422)
    try:
        hours = slot_rules.valid_hours(data.workingHours)
    except ValueError as error:
        raise ApiError("validation_error", str(error), 422) from error
    if not any(hours.values()):
        raise ApiError("validation_error", "Open at least one day for bookings.", 422)
    if data.locationKind == "office" and not data.locationDetail.strip():
        raise ApiError("validation_error", "Add the office address.", 422)
    if data.locationKind == "meet" and data.locationDetail.strip():
        if not data.locationDetail.strip().startswith("https://meet.google.com/"):
            raise ApiError(
                "validation_error", "A Google Meet link starts with https://meet.google.com/", 422
            )
    if data.slug is not None and data.slug != page.slug:
        slug = data.slug.strip().casefold()
        if not SLUG.fullmatch(slug):
            raise ApiError(
                "validation_error",
                "The short link is 4 to 40 small letters, numbers and dashes.",
                422,
            )
        if slug in RESERVED:
            raise ApiError("slug_taken", "That short link is taken. Try another.", 409)
        page.slug = slug
    if data.crmId:
        # Enquiries land in this workspace: one of this company's the person may use.
        await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions, int(data.crmId))
        page.crm_id = int(data.crmId)
    if data.whatsappTemplateId:
        page.whatsapp_template_id = int(data.whatsappTemplateId)
    elif "whatsappTemplateId" in data.model_fields_set:
        page.whatsapp_template_id = None
    page.owner_id = owner
    page.team_member_ids = team
    page.title = data.title.strip()
    page.description = data.description.strip()
    page.durations = data.durations
    if data.timezone:
        page.timezone = _zone(data.timezone)
    page.working_hours = hours
    page.buffer_before, page.buffer_after = data.bufferBefore, data.bufferAfter
    page.min_notice_minutes, page.max_days_ahead = data.minNoticeMinutes, data.maxDaysAhead
    page.questions = data.questions.model_dump()
    page.location_kind, page.location_detail = data.locationKind, data.locationDetail.strip()
    page.active = data.active
    page.updated_at = now()


async def _save(db: AsyncSession, page: BookingPage) -> None:
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError as error:
        raise ApiError("slug_taken", "That short link is taken. Try another.", 409) from error


async def create_page(db: AsyncSession, actor: Actor, data: BookingPageIn) -> BookingPageOut:
    tenant = await db.get(Tenant, actor.session.tenant_id)
    page = BookingPage(
        tenant_id=actor.session.tenant_id,
        slug=_slugify(data.title),
        owner_id=actor.user.id,
        timezone=(tenant.timezone if tenant else None) or "Asia/Kolkata",
        created_by=actor.user.id,
        team_member_ids=[],
        working_hours={},
    )
    await _apply(db, actor, page, data)
    db.add(page)
    await _save(db, page)
    record(
        db,
        "booking_page.created",
        user_id=actor.user.id,
        tenant_id=page.tenant_id,
        details={"page_id": page.id, "slug": page.slug},
    )
    return await _out(db, page)


async def update_page(
    db: AsyncSession, actor: Actor, page_id: int, data: BookingPageIn
) -> BookingPageOut:
    page = await _page(db, actor, page_id, write=True)
    await _apply(db, actor, page, data)
    await _save(db, page)
    record(
        db,
        "booking_page.updated",
        user_id=actor.user.id,
        tenant_id=page.tenant_id,
        details={"page_id": page.id},
    )
    return await _out(db, page)


async def archive_page(db: AsyncSession, actor: Actor, page_id: int) -> None:
    page = await _page(db, actor, page_id, write=True)
    page.archived_at, page.active = now(), False
    # The short link may be used again by a new page.
    page.slug = f"x{page.id}-{secrets.token_hex(4)}"
    await db.flush()
    record(
        db,
        "booking_page.archived",
        user_id=actor.user.id,
        tenant_id=page.tenant_id,
        details={"page_id": page.id},
    )


async def list_bookings(db: AsyncSession, actor: Actor, page_id: int) -> list[BookingOut]:
    page = await _page(db, actor, page_id, write=False)
    rows = (
        await db.scalars(
            select(Booking)
            .where(
                Booking.tenant_id == page.tenant_id,
                Booking.page_id == page.id,
                Booking.starts_at >= now() - timedelta(days=30),
            )
            .order_by(Booking.starts_at)
            .limit(200)
        )
    ).all()
    names = await _names(db, sorted({b.assigned_to for b in rows}))
    return [
        BookingOut(
            id=str(b.id),
            pageId=str(page.id),
            pageTitle=page.title,
            name=b.name,
            phone=b.phone,
            email=b.email,
            requirement=b.requirement,
            startsAt=b.starts_at,
            endsAt=b.ends_at,
            status=b.status,
            assignedTo=PersonOut(id=str(b.assigned_to), name=names.get(b.assigned_to, "")),
            leadId=str(b.lead_id) if b.lead_id else None,
            activityId=str(b.activity_id) if b.activity_id else None,
            emailStatus=b.email_status,
            whatsappStatus=b.whatsapp_status,
            createdAt=b.created_at,
        )
        for b in rows
    ]


# ── The customer side ────────────────────────────────────────────────────────────────────────


async def _public_page(db: AsyncSession, slug: str, *, lock: bool = False) -> BookingPage:
    slug = slug.casefold()
    if not SLUG.fullmatch(slug):
        raise ApiError(*_NOT_FOUND)
    tenant_id = await db.scalar(text("SELECT booking_page_tenant(:s)"), {"s": slug})
    if tenant_id is None:
        raise ApiError(*_NOT_FOUND)
    await set_context(db, tenant_id=int(tenant_id))
    query = select(BookingPage).where(
        BookingPage.tenant_id == int(tenant_id), BookingPage.slug == slug
    )
    page = await db.scalar(query.with_for_update() if lock else query)
    if page is None or not page.active or page.archived_at is not None:
        raise ApiError(*_NOT_FOUND)
    return page


def _count_read(page: BookingPage) -> None:
    ts = now()
    if page.window_at is None or page.window_at < ts - timedelta(hours=1):
        page.window_at, page.window_gets = ts, 0
    page.window_gets = (page.window_gets or 0) + 1
    if page.window_gets > READS_PER_PAGE_HOUR:
        raise ApiError(
            "rate_limited", "This page is busy right now. Try again in a while.", 429, commit=True
        )


async def _company(db: AsyncSession, tenant_id: int) -> str:
    tenant = await db.get(Tenant, tenant_id)
    return (tenant.display_name or tenant.name) if tenant else ""


async def _host(db: AsyncSession, page: BookingPage) -> str:
    if page.team_member_ids:
        return "Our team"
    return (await _names(db, [page.owner_id])).get(page.owner_id, "")


def _location_label(page: BookingPage, *, booked: bool) -> str:
    if page.location_kind == "office":
        return f"At our office: {page.location_detail}"
    if page.location_kind == "meet":
        if booked and page.location_detail:
            return f"Google Meet: {page.location_detail}"
        return (
            "Google Meet (the link comes with your confirmation)"
            if page.location_detail
            else ("Online meeting (the link will be shared with you)")
        )
    return "Phone call: we will call you on the number you give"


async def public_page(db: AsyncSession, slug: str) -> PublicPageOut:
    page = await _public_page(db, slug, lock=True)
    _count_read(page)
    return PublicPageOut(
        company=await _company(db, page.tenant_id),
        title=page.title,
        description=page.description,
        host=await _host(db, page),
        durations=list(page.durations),
        timezone=page.timezone,
        locationKind=page.location_kind,
        locationLabel=_location_label(page, booked=False),
        questions=Questions.model_validate(page.questions or {}),
        maxDaysAhead=page.max_days_ahead,
        whatsappOffered=page.whatsapp_template_id is not None,
    )


async def _open_for(
    db: AsyncSession,
    page: BookingPage,
    duration: int,
    first: date,
    days: int,
    *,
    people: list[int] | None = None,
    skip_activity: int | None = None,
) -> dict[int, list[datetime]]:
    """Open start times per person over these days."""
    rules = _rules(page, duration)
    zone = ZoneInfo(page.timezone)
    start = datetime.combine(first, datetime.min.time(), tzinfo=zone)
    end = start + timedelta(days=days + 1)
    out: dict[int, list[datetime]] = {}
    for person in people or _members(page):
        busy = await busy_for(db, page.tenant_id, person, start, end, skip_activity=skip_activity)
        out[person] = slot_rules.open_slots(rules, now(), first, days, busy)
    return out


async def public_slots(
    db: AsyncSession, slug: str, first: date | None, days: int, duration: int | None
) -> SlotsOut:
    page = await _public_page(db, slug, lock=True)
    _count_read(page)
    length = duration if duration in page.durations else page.durations[0]
    today = now().astimezone(ZoneInfo(page.timezone)).date()
    first = max(first or today, today)
    days = max(1, min(days, 14))
    rules = _rules(page, length)
    per_person = await _open_for(db, page, length, first, days)
    starts = sorted({s for times in per_person.values() for s in times})
    grouped: dict[date, list[datetime]] = {}
    for s in starts:
        grouped.setdefault(s.astimezone(ZoneInfo(page.timezone)).date(), []).append(s)
    return SlotsOut(
        timezone=page.timezone,
        duration=length,
        lastDay=slot_rules.last_day(rules, now()),
        days=[
            SlotDay(
                date=first + timedelta(days=i), slots=grouped.get(first + timedelta(days=i), [])
            )
            for i in range(days)
            if first + timedelta(days=i) <= slot_rules.last_day(rules, now())
        ],
    )


async def _limit(db: AsyncSession, page: BookingPage, ip: str) -> None:
    hashed = _ip_hash(ip)
    since = now() - timedelta(hours=1)
    await db.execute(
        delete(BookingAttempt).where(
            BookingAttempt.tenant_id == page.tenant_id,
            BookingAttempt.page_id == page.id,
            BookingAttempt.created_at < now() - timedelta(days=1),
        )
    )
    mine, total = (
        await db.execute(
            select(
                func.count().filter(BookingAttempt.ip_hash == hashed),
                func.count(),
            ).where(
                BookingAttempt.tenant_id == page.tenant_id,
                BookingAttempt.page_id == page.id,
                BookingAttempt.created_at > since,
            )
        )
    ).one()
    db.add(BookingAttempt(tenant_id=page.tenant_id, page_id=page.id, ip_hash=hashed))
    await db.flush()
    if mine >= ATTEMPTS_PER_IP_HOUR or total >= ATTEMPTS_PER_PAGE_HOUR:
        raise ApiError(
            "rate_limited", "Too many tries. Please try again in an hour.", 429, commit=True
        )


async def _lock_people(db: AsyncSession, tenant_id: int, people: list[int]) -> None:
    for person in sorted(set(people)):
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"booking:{tenant_id}:{person}"},
        )


async def _pick(db: AsyncSession, page: BookingPage, start: datetime, duration: int) -> int | None:
    """The person who takes this time: the next in turn who is free then."""
    people = _members(page)
    await _lock_people(db, page.tenant_id, people)
    local_day = start.astimezone(ZoneInfo(page.timezone)).date()
    free = await _open_for(db, page, duration, local_day, 1)
    order = [people[(page.rr_cursor + step) % len(people)] for step in range(1, len(people) + 1)]
    for person in order:
        if start in free.get(person, []) and await active_member(db, page.tenant_id, person):
            if page.team_member_ids:
                page.rr_cursor = people.index(person)
            return person
    return None


def _check_answers(page: BookingPage, data: BookIn) -> None:
    questions = Questions.model_validate(page.questions or {})
    if data.website.strip() or data.elapsedMs < MIN_FORM_MS:
        raise ApiError(
            "booking_refused",
            "We could not take this booking. Please try again.",
            422,
            commit=True,
        )
    if questions.email == "required" and data.email is None:
        raise ApiError("validation_error", "Please add your email.", 422)
    if questions.requirement == "required" and not data.requirement.strip():
        raise ApiError("validation_error", "Please tell us what you need.", 422)
    if data.duration not in page.durations:
        raise ApiError("validation_error", "Pick one of the meeting lengths shown.", 422)


async def _capture(
    db: AsyncSession, page: BookingPage, data: BookIn, person: int, booking_id: int
) -> tuple[int, int]:
    from janus_api.crm.service import capture, manual_connection
    from janus_api.sources.models import IngestReceipt

    connection = await manual_connection(db, page.tenant_id)
    receipt = IngestReceipt(
        tenant_id=page.tenant_id,
        connection_id=connection.id,
        idempotency_key=f"booking:{booking_id}",
        payload_hash=hashlib.sha256(f"booking:{booking_id}".encode()).hexdigest(),
        received_day=now().date(),
    )
    db.add(receipt)
    await db.flush()
    questions = Questions.model_validate(page.questions or {})
    fields = {
        "name": data.name.strip(),
        "phone": data.phone,
        "email": str(data.email) if data.email and questions.email != "off" else "",
        "requirement": data.requirement.strip() if questions.requirement != "off" else "",
    }
    fields = {k: v for k, v in fields.items() if v}
    label = f"Booking link – {page.title}"[:120]
    try:
        contact_id, lead_id, _ = await capture(
            db,
            page.tenant_id,
            receipt.id,
            fields,
            person,
            source="booking_link",
            crm_id=page.crm_id,
            owner_fixed=True,
            rotate=False,
            repeat_mode="open_lead",
            source_label=label,
        )
    except ProcessingError as error:
        if error.code == "invalid_phone":
            raise ApiError(
                "validation_error", "Check the phone number (10 digits, or with +91).", 422
            ) from error
        if error.code != "contact_identity_conflict":
            raise ApiError("validation_error", "Check your details and try again.", 422) from error
        # The phone and the email belong to two different customers: go by the phone.
        fields.pop("email", None)
        contact_id, lead_id, _ = await capture(
            db,
            page.tenant_id,
            receipt.id,
            fields,
            person,
            source="booking_link",
            crm_id=page.crm_id,
            owner_fixed=True,
            rotate=False,
            repeat_mode="open_lead",
            source_label=label,
        )
    return contact_id, lead_id


def _details(page: BookingPage, booking: Booking, company: str, link: str) -> str:
    lines = [
        f"Hello {booking.name},",
        "",
        f"Your meeting with {company} is booked.",
        "",
        f"What: {page.title}",
        f"When: {_when(booking.starts_at, page.timezone)}"
        f" ({int((booking.ends_at - booking.starts_at).total_seconds() // 60)} minutes)",
        f"Where: {_location_label(page, booked=True)}",
        "",
        f"To reschedule or cancel: {link}",
    ]
    return "\n".join(lines)


async def _confirm(
    db: AsyncSession,
    page: BookingPage,
    booking: Booking,
    data: BookIn,
    token: str,
    lead: Lead | None,
    contact: Contact | None,
) -> None:
    company = await _company(db, page.tenant_id)
    if booking.email and not await sandbox.is_sandbox(db, page.tenant_id):
        try:
            await mailer.get_sender().send(
                booking.email,
                f"Booked: {page.title} on {_when(booking.starts_at, page.timezone)}",
                _details(page, booking, company, manage_url(token)),
            )
            booking.email_status = "sent"
        except ApiError:
            booking.email_status = "failed"
    if not (page.whatsapp_template_id and data.whatsappOptIn and contact and contact.phone_e164):
        return
    from janus_api.crm import sequences_send
    from janus_api.crm.template_models import MessageTemplate
    from janus_api.privacy import consent as consent_log

    await consent_log.record_many(
        db, contact, ["whatsapp"], "granted", "booking_page", note=f"Booked {page.title}"[:300]
    )
    contact.whatsapp_opt_in = True
    contact.consent_source = "Booking link"
    contact.consent_updated_at = now()
    template = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == page.tenant_id,
            MessageTemplate.id == page.whatsapp_template_id,
        )
    )
    account = await sequences_send.channel_account(db, "whatsapp", None)
    if template is None or account is None:
        booking.whatsapp_status = "no_whatsapp_number"
        return
    try:
        values = await sequences_send.context(
            db, page.tenant_id, lead, contact, booking.assigned_to
        )
        thread = await sequences_send.thread_for(db, account, contact, lead)
        async with db.begin_nested():
            await sequences_send.send_whatsapp(
                db,
                account=account,
                thread=thread,
                contact=contact,
                template=template,
                config={},
                values=values,
                sender_id=None,
                client_key=f"booking:{booking.id}",
                marks={},
                label="Booking link",
            )
        booking.whatsapp_status = "queued"
    except sequences_send.StepError as error:
        booking.whatsapp_status = error.code[:40]
    except ApiError as error:
        booking.whatsapp_status = error.code[:40]


async def _tell(
    db: AsyncSession, page: BookingPage, booking: Booking, what: str, body: str
) -> None:
    await notifications.tell(
        db,
        page.tenant_id,
        booking.assigned_to,
        "booking",
        f"{what}: {booking.name}, {_when(booking.starts_at, page.timezone)}",
        f"/activities?open={booking.activity_id}" if booking.activity_id else "/booking-links",
        body=body,
        record_id=booking.id,
    )


def _manage_out(page: BookingPage, booking: Booking, company: str, host: str) -> ManageOut:
    return ManageOut(
        company=company,
        title=page.title,
        slug=page.slug,
        host=host,
        name=booking.name,
        startsAt=booking.starts_at,
        endsAt=booking.ends_at,
        duration=int((booking.ends_at - booking.starts_at).total_seconds() // 60),
        timezone=page.timezone,
        status=booking.status,
        location=_location_label(page, booked=True),
        canChange=booking.status == "confirmed" and booking.starts_at > now(),
    )


async def book(db: AsyncSession, slug: str, data: BookIn, ip: str) -> BookedOut:
    page = await _public_page(db, slug, lock=True)
    await _limit(db, page, ip)
    try:
        _check_answers(page, data)
    except ApiError as error:
        error.commit = True  # The try still counts towards the limit.
        raise
    start = data.start
    if start.tzinfo is None:
        raise ApiError("validation_error", "Pick a time from the list.", 422)
    person = await _pick(db, page, start, data.duration)
    if person is None:
        raise ApiError(
            "slot_taken",
            "That time was just taken or is no longer open. Pick another.",
            409,
            commit=True,
        )
    token, hashed = _manage_token()
    booking = Booking(
        tenant_id=page.tenant_id,
        page_id=page.id,
        assigned_to=person,
        starts_at=start,
        ends_at=start + timedelta(minutes=data.duration),
        name=data.name.strip(),
        phone=None,
        email=str(data.email).casefold() if data.email else None,
        requirement=data.requirement.strip(),
        manage_hash=hashed,
    )
    db.add(booking)
    await db.flush()
    contact_id, lead_id = await _capture(db, page, data, person, booking.id)
    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == page.tenant_id, Contact.id == contact_id)
    )
    lead = await db.scalar(select(Lead).where(Lead.tenant_id == page.tenant_id, Lead.id == lead_id))
    booking.contact_id, booking.lead_id = contact_id, lead_id
    booking.phone = contact.phone_e164 if contact else None
    detail = [f'Booked through the booking link "{page.title}".']
    if booking.requirement:
        detail.append(f"Requirement: {booking.requirement}")
    if booking.email:
        detail.append(f"Email: {booking.email}")
    activity = Activity(
        tenant_id=page.tenant_id,
        kind="meeting",
        subject=f"{page.title} with {booking.name}"[:500],
        description="\n".join(detail),
        lead_id=lead_id,
        contact_id=contact_id,
        owner_id=person,
        assigned_to=person,
        due_at=start,
        duration_seconds=data.duration * 60,
        source="manual",
        source_key=f"booking:{booking.id}",
        crm_id=lead.crm_id if lead else page.crm_id,
        location=_location_label(page, booked=True)[:500],
    )
    db.add(activity)
    await db.flush()
    booking.activity_id = activity.id
    if lead is not None:
        lead.last_activity_at = now()
    await calendar.activity_changed(db, page.tenant_id, activity.id)
    await _tell(db, page, booking, "New booking", booking.requirement[:300])
    record(
        db,
        "booking.created",
        tenant_id=page.tenant_id,
        details={"booking_id": booking.id, "page_id": page.id, "lead_id": lead_id},
    )
    await _confirm(db, page, booking, data, token, lead, contact)
    await db.flush()
    out = _manage_out(page, booking, await _company(db, page.tenant_id), await _host(db, page))
    return BookedOut(**out.model_dump(), manageUrl=manage_url(token))


async def _managed(db: AsyncSession, token: str) -> tuple[BookingPage, Booking]:
    hashed = manage_hash(token)
    if hashed is None:
        raise ApiError(*_MANAGE_NOT_FOUND)
    tenant_id = await db.scalar(text("SELECT booking_manage_tenant(:h)"), {"h": hashed})
    if tenant_id is None:
        raise ApiError(*_MANAGE_NOT_FOUND)
    await set_context(db, tenant_id=int(tenant_id))
    booking = await db.scalar(
        select(Booking)
        .where(Booking.tenant_id == int(tenant_id), Booking.manage_hash == hashed)
        .with_for_update()
    )
    if booking is None:
        raise ApiError(*_MANAGE_NOT_FOUND)
    page = await db.scalar(
        select(BookingPage).where(
            BookingPage.tenant_id == booking.tenant_id, BookingPage.id == booking.page_id
        )
    )
    if page is None:
        raise ApiError(*_MANAGE_NOT_FOUND)
    return page, booking


async def manage(db: AsyncSession, token: str) -> ManageOut:
    page, booking = await _managed(db, token)
    return _manage_out(page, booking, await _company(db, page.tenant_id), await _host(db, page))


def _refuse_change(booking: Booking) -> None:
    if booking.status != "confirmed":
        raise ApiError("booking_closed", "This booking was cancelled.", 409)
    if booking.starts_at <= now():
        raise ApiError("booking_closed", "This meeting has already started or passed.", 409)


async def cancel(db: AsyncSession, token: str, data: CancelIn, ip: str) -> ManageOut:
    page, booking = await _managed(db, token)
    _refuse_change(booking)
    booking.status, booking.cancelled_at = "cancelled", now()
    activity = None
    if booking.activity_id:
        activity = await db.scalar(
            select(Activity).where(
                Activity.tenant_id == booking.tenant_id, Activity.id == booking.activity_id
            )
        )
        if activity is not None and activity.deleted_at is None:
            activity.deleted_at = now()
    if booking.lead_id:
        reason = data.reason.strip()
        db.add(
            Activity(
                tenant_id=booking.tenant_id,
                kind="note",
                subject="Booking cancelled by the customer",
                description=(
                    f"{page.title}, {_when(booking.starts_at, page.timezone)}."
                    + (f" Reason: {reason}" if reason else "")
                ),
                lead_id=booking.lead_id,
                contact_id=booking.contact_id,
                completed_at=now(),
                source="automation",
                crm_id=activity.crm_id if activity else page.crm_id,
            )
        )
    await db.flush()
    if booking.activity_id:
        await calendar.activity_changed(db, booking.tenant_id, booking.activity_id)
    await _tell(db, page, booking, "Booking cancelled", data.reason.strip()[:300])
    record(
        db,
        "booking.cancelled",
        tenant_id=booking.tenant_id,
        details={"booking_id": booking.id},
    )
    company = await _company(db, page.tenant_id)
    if booking.email and not await sandbox.is_sandbox(db, page.tenant_id):
        try:
            await mailer.get_sender().send(
                booking.email,
                f"Cancelled: {page.title} on {_when(booking.starts_at, page.timezone)}",
                f"Hello {booking.name},\n\nYour meeting with {company} on "
                f"{_when(booking.starts_at, page.timezone)} is cancelled. "
                f"Book again any time: {page_url(page.slug)}",
            )
        except ApiError:
            pass
    return _manage_out(page, booking, company, await _host(db, page))


async def reschedule(db: AsyncSession, token: str, data: RescheduleIn, ip: str) -> ManageOut:
    page, booking = await _managed(db, token)
    _refuse_change(booking)
    start = data.start
    if start.tzinfo is None:
        raise ApiError("validation_error", "Pick a time from the list.", 422)
    duration = int((booking.ends_at - booking.starts_at).total_seconds() // 60)
    await _lock_people(db, booking.tenant_id, [booking.assigned_to])
    free = await _open_for(
        db,
        page,
        duration,
        start.astimezone(ZoneInfo(page.timezone)).date(),
        1,
        people=[booking.assigned_to],
        skip_activity=booking.activity_id,
    )
    if start not in free.get(booking.assigned_to, []):
        raise ApiError(
            "slot_taken", "That time was just taken or is no longer open. Pick another.", 409
        )
    before = booking.starts_at
    booking.starts_at, booking.ends_at = start, start + timedelta(minutes=duration)
    booking.reschedule_count += 1
    if booking.activity_id:
        activity = await db.scalar(
            select(Activity).where(
                Activity.tenant_id == booking.tenant_id, Activity.id == booking.activity_id
            )
        )
        if activity is not None:
            activity.due_at = start
            activity.reminded_at = None
            activity.reschedule_count = (activity.reschedule_count or 0) + 1
    await db.flush()
    if booking.activity_id:
        await calendar.activity_changed(db, booking.tenant_id, booking.activity_id)
    await _tell(db, page, booking, "Booking moved", f"Was {_when(before, page.timezone)}")
    record(
        db,
        "booking.rescheduled",
        tenant_id=booking.tenant_id,
        details={"booking_id": booking.id},
    )
    company = await _company(db, page.tenant_id)
    if booking.email and not await sandbox.is_sandbox(db, page.tenant_id):
        try:
            await mailer.get_sender().send(
                booking.email,
                f"Moved: {page.title} to {_when(start, page.timezone)}",
                _details(page, booking, company, manage_url(token)),
            )
        except ApiError:
            pass
    return _manage_out(page, booking, company, await _host(db, page))


async def options(db: AsyncSession, actor: Actor) -> dict[str, list[dict[str, str]]]:
    """People who can take bookings, and the approved WhatsApp templates a page may confirm with."""
    from janus_api.crm.template_models import MessageTemplate
    from janus_api.org.models import Membership

    tenant_id = actor.session.tenant_id
    people = (
        await db.execute(
            select(User.id, User.name)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.tenant_id == tenant_id, Membership.status == "active")
            .order_by(User.name)
        )
    ).all()
    templates = (
        await db.execute(
            select(MessageTemplate.id, MessageTemplate.name).where(
                MessageTemplate.tenant_id == tenant_id,
                MessageTemplate.channel == "whatsapp",
                MessageTemplate.status == "approved",
            )
        )
    ).all()
    tenant = await db.get(Tenant, tenant_id)
    return {
        "people": [{"id": str(i), "name": n} for i, n in people],
        "whatsappTemplates": [{"id": str(i), "name": n} for i, n in templates],
        "companyTimezone": [{"id": (tenant.timezone if tenant else "Asia/Kolkata")}],
    }
