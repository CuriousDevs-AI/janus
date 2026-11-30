"""Notifications for CRM & Sales: /v1/notifications.

Three kinds of thing reach a person's bell:

- Events, stored (notification_events, migration 0185): a lead was given to you by someone else or
  by a source's rotation, a customer opened, accepted or declined your quote. Each row is the
  recipient's alone (the database refuses anyone else). The code that causes one calls `tell`
  inside its own transaction, and the worker sends it to the recipient's browsers afterwards
  (push_once), so a slow push service never delays or breaks that request.
- Customer replies, read live: chats whose customer is waiting for your answer. They are not
  copied into events: the chat itself already says so, clears when you reply, and the inbox
  already sends its own browser notification, so a copy would only go stale or arrive twice.
- What needs you (/v1/crm/analytics/needs-you): overdue tasks, follow-ups and the rest.

Each person chooses, per kind, whether it shows in the bell, as a browser notification, or by
email (/v1/notifications/preferences, crm/notification_prefs.py). The bell leaves out kinds
switched off for it; the worker skips browser and email for kinds switched off there.
"""

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import BigInteger, DateTime, ForeignKey, String, func, or_, select, update
from sqlalchemy import text as sql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import ColumnElement

from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core import email
from janus_api.core.config import get_settings
from janus_api.core.db import Base
from janus_api.core.deps import Db, require
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import notification_prefs
from janus_api.crm.analytics_router import Context as NeedsContext
from janus_api.crm.analytics_router import needs_you
from janus_api.crm.models import Contact, Lead
from janus_api.crm.quote_models import CrmQuote

log = logging.getLogger(__name__)

Kind = Literal["lead_assigned", "quote_viewed", "quote_accepted", "quote_declined"]
WS = "workspace=crm-sales"
# A browser notification about something that happened long ago (the worker was down) is noise.
PUSH_FRESH_FOR = timedelta(hours=1)


class NotificationEvent(Base):
    __tablename__ = "notification_events"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    actor_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(30))
    record_id: Mapped[int | None] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(300), server_default="")
    link: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ── Writing events ──


async def tell(
    db: AsyncSession,
    tenant_id: int,
    user_id: int | None,
    kind: Kind,
    title: str,
    link: str,
    *,
    body: str = "",
    actor_id: int | None = None,
    record_id: int | None = None,
) -> None:
    """Tells one person something happened, in the caller's transaction. Nobody is told about
    what they did themselves. Written without RETURNING: the row is the recipient's, and the
    person causing it may not read it back."""
    if user_id is None or user_id == actor_id:
        return
    # Plain SQL on purpose: an ORM or Core insert adds RETURNING id, which Postgres checks
    # against the read policy, and the row is not the writer's to read.
    await db.execute(
        sql(
            "INSERT INTO notification_events"
            " (tenant_id, user_id, actor_id, kind, record_id, title, body, link)"
            " VALUES (:tenant_id, :user_id, :actor_id, :kind, :record_id, :title, :body, :link)"
        ),
        {
            "tenant_id": tenant_id,
            "user_id": user_id,
            "actor_id": actor_id,
            "kind": kind,
            "record_id": record_id,
            "title": title[:200],
            "body": body[:300],
            "link": link[:300],
        },
    )


async def _name(db: AsyncSession, user_id: int | None) -> str | None:
    if user_id is None:
        return None
    name: str | None = await db.scalar(select(User.name).where(User.id == user_id))
    return name


def _source(source: str) -> str:
    from janus_api.crm.schemas import _SOURCE_LABELS

    return _SOURCE_LABELS.get(source, source.replace("_", " ").title())


async def lead_given(
    db: AsyncSession,
    tenant_id: int,
    lead_id: int,
    owner_id: int | None,
    customer: str | None,
    source: str,
    requirement: str,
    actor_id: int | None,
) -> None:
    """A new lead now belongs to `owner_id`: from a source, the rotation, or a colleague."""
    if owner_id is None or owner_id == actor_id:
        return
    who = customer or "a new customer"
    by = await _name(db, actor_id)
    title = f"{by} gave you a new lead: {who}" if by else f"New lead for you: {who}"
    body = f"From {_source(source)}" + (f" · {requirement.strip()}" if requirement.strip() else "")
    await tell(
        db,
        tenant_id,
        owner_id,
        "lead_assigned",
        title,
        f"/leads/{lead_id}?{WS}",
        body=body,
        actor_id=actor_id,
        record_id=lead_id,
    )


async def leads_assigned(
    db: AsyncSession,
    tenant_id: int,
    actor_id: int,
    owner_id: int | None,
    leads: Sequence[Lead],
) -> None:
    """Someone handed these leads to `owner_id`. Call it before the owners change: leads that
    were already theirs are not news. Many leads at once make one notification, not a flood."""
    if owner_id is None or owner_id == actor_id:
        return
    moved = [lead for lead in leads if lead.owner_id != owner_id]
    if not moved:
        return
    by = await _name(db, actor_id) or "Someone"
    if len(moved) == 1:
        lead = moved[0]
        customer = await db.scalar(
            select(Contact.name).where(
                Contact.tenant_id == tenant_id, Contact.id == lead.contact_id
            )
        )
        await tell(
            db,
            tenant_id,
            owner_id,
            "lead_assigned",
            f"{by} assigned you the lead {customer or 'without a name'}",
            f"/leads/{lead.id}?{WS}",
            body=lead.requirement.strip() if lead.requirement else "",
            actor_id=actor_id,
            record_id=lead.id,
        )
        return
    await tell(
        db,
        tenant_id,
        owner_id,
        "lead_assigned",
        f"{by} assigned you {len(moved)} leads",
        f"/leads?{WS}",
        actor_id=actor_id,
    )


async def quote_answered(db: AsyncSession, quote: CrmQuote, kind: Kind, detail: str = "") -> None:
    """The customer opened, accepted or declined a quote through its link: its owner (or, with no
    owner, whoever made it) is told."""
    customer = (quote.bill_to or {}).get("name") or (quote.bill_to or {}).get("company")
    who = customer or "The customer"
    verb = {"quote_viewed": "opened", "quote_accepted": "accepted", "quote_declined": "declined"}
    await tell(
        db,
        quote.tenant_id,
        quote.owner_id or quote.created_by,
        kind,
        f"{who} {verb.get(kind, 'answered')} quote {quote.number}",
        f"/quotes/{quote.id}?{WS}",
        body=detail,
        record_id=quote.id,
    )


# ── Browser notifications, from the worker ──


async def push_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Sends one new event to its recipient's browsers, and by email if they asked for that;
    False when none is waiting. Their preferences (My account → Notifications) are read first:
    a channel they switched off is skipped. The event is marked sent first, in its own
    transaction: a push or mail service that is down must not make the worker repeat it forever,
    and a failure here never touches the event itself."""
    from janus_api.push import service as push

    async with factory() as db, db.begin():
        claim = (await db.execute(sql("SELECT * FROM public.claim_notification_push()"))).first()
    if claim is None:
        return False
    if claim.created_at < now() - PUSH_FRESH_FOR:
        return True
    try:
        async with factory() as db, db.begin():
            prefs = await notification_prefs.for_person(db, claim.tenant_id, claim.user_id)
            address = await db.scalar(
                select(User.email).where(
                    User.id == claim.user_id, User.email_verified_at.is_not(None)
                )
            )
    except Exception as error:  # Unreadable preferences: send nothing rather than the wrong way.
        log.warning('{"event": "notification_prefs_failed", "type": "%s"}', type(error).__name__)
        return True
    if notification_prefs.wants(prefs, claim.kind, "push") and push._private_key() is not None:
        try:
            async with factory() as db, db.begin():
                await push.send_to_user(
                    db,
                    claim.user_id,
                    [claim.tenant_id],
                    {
                        "title": claim.title[:120],
                        "body": claim.body[:200],
                        "url": claim.link,
                        "tag": f"notification-{claim.id}",
                    },
                )
        except Exception as error:  # Best effort: the event is in the bell either way.
            log.warning('{"event": "notification_push_failed", "type": "%s"}', type(error).__name__)
    if notification_prefs.wants(prefs, claim.kind, "email") and address:
        subject, text = _email(claim.title, claim.body, claim.link)
        try:
            await email.get_sender().send(str(address), subject, text)
        except ApiError:  # Best effort, like the browser notification.
            log.warning('{"event": "notification_email_failed"}')
    return True


def _email(title: str, body: str, link: str) -> tuple[str, str]:
    url = f"{get_settings().frontend_url.rstrip('/')}{link}"
    lines = [title, ""] + ([body, ""] if body else [])
    lines += [
        f"Open it in Janus: {url}",
        "",
        "You get this email because you switched it on in My account, Notifications."
        " Switch it off there at any time.",
    ]
    return title[:150], "\n".join(lines)


# ── API ──

router = APIRouter(prefix="/v1/notifications", tags=["Notifications"])
Reader = Annotated[Actor, Depends(require("leads:read_own"))]


class EventOut(BaseModel):
    id: str
    kind: str
    title: str
    body: str
    link: str
    createdAt: datetime
    read: bool


class EventPage(BaseModel):
    items: list[EventOut]
    nextBefore: str | None


class ReplyOut(BaseModel):
    conversationId: str
    customer: str
    preview: str
    at: datetime | None
    link: str


class NeedItem(BaseModel):
    kind: str
    count: int
    text: str
    severity: str


class SummaryOut(BaseModel):
    unreadEvents: int
    waitingReplies: int
    needsYou: int
    total: int
    replies: list[ReplyOut]
    needs: list[NeedItem]


def _out(row: NotificationEvent) -> EventOut:
    return EventOut(
        id=str(row.id),
        kind=row.kind,
        title=row.title,
        body=row.body,
        link=row.link,
        createdAt=row.created_at,
        read=row.read_at is not None,
    )


def _mine(actor: Actor) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    # Row-level security already keeps each person to their own; the filter keeps it so even
    # under a role that bypasses it.
    return (
        NotificationEvent.tenant_id == actor.session.tenant_id,
        NotificationEvent.user_id == actor.user.id,
    )


@router.get("", response_model=EventPage)
async def list_events(
    actor: Reader,
    db: Db,
    before: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> EventPage:
    """This person's notifications, newest first, `limit` at a time (`before` the last id)."""
    prefs = await notification_prefs.mine(db, actor.session.tenant_id, actor.user.id)
    q = select(NotificationEvent).where(
        *_mine(actor), NotificationEvent.kind.in_(notification_prefs.shown(prefs))
    )
    if before is not None:
        q = q.where(NotificationEvent.id < before)
    rows = (await db.scalars(q.order_by(NotificationEvent.id.desc()).limit(limit + 1))).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return EventPage(
        items=[_out(r) for r in rows], nextBefore=str(rows[-1].id) if more and rows else None
    )


async def waiting_replies(
    db: AsyncSession, actor: Actor, limit: int = 10
) -> tuple[int, list[ReplyOut]]:
    """Chats whose customer wrote last and is waiting for this person: assigned to them, or
    nobody's in the inbox but their customer (they own the lead)."""
    from janus_api.whatsapp.models import Conversation

    tenant_id, me = actor.session.tenant_id, actor.user.id
    mine = or_(
        Conversation.assigned_user_id == me,
        Conversation.assigned_user_id.is_(None)
        & Conversation.lead_id.in_(
            select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.owner_id == me)
        ),
    )
    where = (
        Conversation.tenant_id == tenant_id,
        Conversation.awaiting_since.is_not(None),
        Conversation.status != "closed",
        or_(Conversation.snoozed_until.is_(None), Conversation.snoozed_until <= now()),
        mine,
    )
    count = await db.scalar(select(func.count()).select_from(Conversation).where(*where)) or 0
    rows = (
        await db.execute(
            select(Conversation, Contact.name)
            .join(
                Contact,
                (Contact.tenant_id == Conversation.tenant_id)
                & (Contact.id == Conversation.contact_id),
            )
            .where(*where)
            .order_by(Conversation.last_inbound_at.desc().nulls_last(), Conversation.id.desc())
            .limit(limit)
        )
    ).all()
    return count, [
        ReplyOut(
            conversationId=str(c.id),
            customer=name or "A customer",
            preview=(c.last_message_body or "")[:140],
            at=c.last_inbound_at,
            link=f"/inbox?c={c.id}&{WS}",
        )
        for c, name in rows
    ]


@router.get("/unread", response_model=SummaryOut)
async def unread(actor: Reader, db: Db, c: NeedsContext) -> SummaryOut:
    """What the bell shows: unread events, customers waiting for a reply, and what needs you.
    Kinds this person switched off for the bell are left out."""
    prefs = await notification_prefs.mine(db, actor.session.tenant_id, actor.user.id)
    events = (
        await db.scalar(
            select(func.count())
            .select_from(NotificationEvent)
            .where(
                *_mine(actor),
                NotificationEvent.read_at.is_(None),
                NotificationEvent.kind.in_(notification_prefs.shown(prefs)),
            )
        )
        or 0
    )
    replies, recent = 0, []
    if prefs["customer_waiting"]["in_app"]:
        replies, recent = await waiting_replies(db, actor)
    needs = await needs_you(c, db)
    needed = sum(n.count for n in needs)
    return SummaryOut(
        unreadEvents=events,
        waitingReplies=replies,
        needsYou=needed,
        total=events + replies + needed,
        replies=recent,
        needs=[
            NeedItem(kind=n.kind, count=n.count, text=n.text, severity=n.severity) for n in needs
        ],
    )


@router.post("/read-all", status_code=204)
async def read_all(actor: Reader, db: Db) -> Response:
    await db.execute(
        update(NotificationEvent)
        .where(*_mine(actor), NotificationEvent.read_at.is_(None))
        .values(read_at=now())
    )
    return Response(status_code=204)


class PrefOut(BaseModel):
    kind: str
    inApp: bool
    push: bool
    # None: email is not offered for this kind.
    email: bool | None


class PrefsOut(BaseModel):
    items: list[PrefOut]
    # False until this person saves their own choices: they get the defaults.
    saved: bool


class PrefIn(BaseModel):
    kind: str
    inApp: bool
    push: bool
    email: bool | None = None


class PrefsIn(BaseModel):
    items: list[PrefIn]


def _prefs_out(prefs: notification_prefs.Prefs, saved: bool) -> PrefsOut:
    return PrefsOut(
        items=[
            PrefOut(
                kind=kind,
                inApp=channels["in_app"],
                push=channels["push"],
                email=channels.get("email"),
            )
            for kind, channels in prefs.items()
        ],
        saved=saved,
    )


@router.get("/preferences", response_model=PrefsOut)
async def get_preferences(actor: Reader, db: Db) -> PrefsOut:
    """Your own choices of what reaches you, and where, in this company (defaults until saved)."""
    row = await notification_prefs.stored(db, actor.session.tenant_id, actor.user.id)
    return _prefs_out(notification_prefs.resolve(row), row is not None)


@router.put("/preferences", response_model=PrefsOut)
async def put_preferences(data: PrefsIn, actor: Reader, db: Db) -> PrefsOut:
    """Saves your own choices. Kinds left out keep what they were; email is ignored where it is
    not offered."""
    from sqlalchemy.dialects.postgresql import insert

    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    unknown = sorted({item.kind for item in data.items} - set(notification_prefs.KINDS))
    if unknown:
        raise ApiError(
            "unknown_notification", f"Unknown kind of notification: {', '.join(unknown)}.", 422
        )
    prefs = notification_prefs.resolve(await notification_prefs.stored(db, tenant_id, user_id))
    for item in data.items:
        channels = prefs[item.kind]
        channels["in_app"], channels["push"] = item.inApp, item.push
        if "email" in channels and item.email is not None:
            channels["email"] = item.email
    stored = {kind: dict(channels) for kind, channels in prefs.items()}
    await db.execute(
        insert(notification_prefs.UserNotificationPrefs)
        .values(tenant_id=tenant_id, user_id=user_id, prefs=stored)
        .on_conflict_do_update(
            index_elements=["tenant_id", "user_id"], set_={"prefs": stored, "updated_at": now()}
        )
    )
    return _prefs_out(prefs, True)


@router.post("/{event_id}/read", status_code=204)
async def read_one(event_id: int, actor: Reader, db: Db) -> Response:
    found = await db.scalar(
        select(NotificationEvent.id).where(*_mine(actor), NotificationEvent.id == event_id)
    )
    if found is None:
        raise ApiError("not_found", "Notification not found.", 404)
    await db.execute(
        update(NotificationEvent)
        .where(NotificationEvent.id == event_id, NotificationEvent.read_at.is_(None))
        .values(read_at=now())
    )
    return Response(status_code=204)
