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

Whether each kind shows in the bell, as a browser notification, or by email is Janus's default,
then the company's (/v1/notifications/company-defaults, the Owner and admins), then the person's
own choice (/v1/notifications/preferences), resolved in crm/notification_prefs.py. The bell
leaves out kinds switched off for it; the worker skips browser and email for kinds switched off.
"""

import logging
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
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
from janus_api.crm import field_security, notification_prefs
from janus_api.crm.analytics_router import Context as NeedsContext
from janus_api.crm.analytics_router import needs_you
from janus_api.crm.models import Contact, Lead
from janus_api.crm.quote_models import CrmQuote

log = logging.getLogger(__name__)

Kind = Literal[
    "lead_assigned",
    "quote_viewed",
    "quote_accepted",
    "quote_declined",
    "automation",
    "workflow_approval",
    "email_engaged",
    "booking",
    "tasks_withdrawn",
    "task_assigned",
    "request_decided",
    "support_ticket",
]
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


async def name_of(db: AsyncSession, user_id: int | None) -> str | None:
    if user_id is None:
        return None
    name: str | None = await db.scalar(select(User.name).where(User.id == user_id))
    return name


# Who gave someone work opens its notice (`task_given`, `lead_given`, `leads_assigned`). Found by
# the words after the name, so the name as it was written is found even after a rename.
_GIVER = re.compile(
    r"^.+? (?=gave you (?:a task: |\d+ tasks$|a new lead: )|assigned you (?:the lead |\d+ leads$)"
    r"|handed you \d+ )"
)


def _unnamed(kind: str, title: str, hidden: frozenset[str]) -> str:
    """A notice's title as its recipient may read it: with Owner hidden from them, not naming who
    gave them a task or a lead, as the task and the lead themselves do not."""
    if "owner" not in hidden or kind not in ("task_assigned", "lead_assigned"):
        return title
    return _GIVER.sub("A colleague ", title, count=1)


def _source(source: str) -> str:
    from janus_api.crm.schemas import _SOURCE_LABELS

    return _SOURCE_LABELS.get(source, source.replace("_", " ").title())


async def task_given(
    db: AsyncSession,
    tenant_id: int,
    assignee: int | None,
    actor_id: int,
    tasks: Sequence[tuple[int, str, str]],
) -> None:
    """Open tasks someone gave `assignee`, in one notice: (id, subject, what it is about and when
    it is due) each. Nobody is told about tasks they gave themselves."""
    if not tasks or assignee is None or assignee == actor_id:
        return
    by = await name_of(db, actor_id) or "A colleague"
    first, subject, about = tasks[0]
    one = len(tasks) == 1
    await tell(
        db,
        tenant_id,
        assignee,
        "task_assigned",
        f"{by} gave you a task: {subject}" if one else f"{by} gave you {len(tasks)} tasks",
        f"/activities?open={first}&{WS}" if one else f"/activities?{WS}",
        body=about if one else "; ".join(t[1] for t in tasks),
        actor_id=actor_id,
        record_id=first,
    )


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
    by = await name_of(db, actor_id)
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
    by = await name_of(db, actor_id) or "Someone"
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
            # Typed text read as the recipient may see it now (crm/field_security), as in the bell.
            hidden = await field_security.hidden_for(db, claim.tenant_id, claim.user_id)
            address = await db.scalar(
                select(User.email).where(
                    User.id == claim.user_id, User.email_verified_at.is_not(None)
                )
            )
    except Exception as error:  # Unreadable preferences: send nothing rather than the wrong way.
        log.warning('{"event": "notification_prefs_failed", "type": "%s"}', type(error).__name__)
        return True
    title = field_security.scrub_text(_unnamed(claim.kind, claim.title, hidden), hidden)
    body = field_security.scrub_text(claim.body, hidden)
    if notification_prefs.wants(prefs, claim.kind, "push") and push._private_key() is not None:
        try:
            async with factory() as db, db.begin():
                await push.send_to_user(
                    db,
                    claim.user_id,
                    [claim.tenant_id],
                    {
                        "title": title[:120],
                        "body": body[:200],
                        "url": claim.link,
                        "tag": f"notification-{claim.id}",
                    },
                )
        except Exception as error:  # Best effort: the event is in the bell either way.
            log.warning('{"event": "notification_push_failed", "type": "%s"}', type(error).__name__)
    if notification_prefs.wants(prefs, claim.kind, "email") and address:
        subject, text = _email(title, body, claim.link)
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
        "You get this email because it is on for you in My account, Notifications, chosen by"
        " you or by your company's defaults. Switch it off there at any time.",
    ]
    return title[:150], "\n".join(lines)


# ── API ──

# Titles and texts quote what people typed (task subjects, customer names, email subjects): the
# route class reads them through the asker's field access, whenever the event was written.
router = APIRouter(
    prefix="/v1/notifications", tags=["Notifications"], route_class=field_security.FieldSecureRoute
)
# The bell's summary carries no event text: counts, what needs you, and the waiting customers'
# chats, which read as the inbox shows them.
summary_router = APIRouter(prefix="/v1/notifications", tags=["Notifications"])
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


def _out(row: NotificationEvent, settled: bool = False) -> EventOut:
    return EventOut(
        id=str(row.id),
        kind=row.kind,
        title=_unnamed(row.kind, row.title, field_security.current().hidden),
        body=row.body,
        link=row.link,
        createdAt=row.created_at,
        read=row.read_at is not None or settled,
    )


def _settled() -> ColumnElement[bool]:
    """A request to approve a workflow run that someone has decided: read for every approver,
    though only the one who decided could mark their own (each person's rows are their own)."""
    from janus_api.business.service import awaiting_approval

    return (NotificationEvent.kind == "workflow_approval") & ~awaiting_approval(
        NotificationEvent.record_id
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
    q = select(NotificationEvent, _settled()).where(
        *_mine(actor), NotificationEvent.kind.in_(notification_prefs.shown(prefs))
    )
    if before is not None:
        q = q.where(NotificationEvent.id < before)
    rows = (await db.execute(q.order_by(NotificationEvent.id.desc()).limit(limit + 1))).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return EventPage(
        items=[_out(row, bool(settled)) for row, settled in rows],
        nextBefore=str(rows[-1][0].id) if more and rows else None,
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
    # As the inbox reads the chat for them (whatsapp/service.as_read).
    hidden = (await field_security.policy_for(db, actor)).hidden
    return count, [
        ReplyOut(
            conversationId=str(c.id),
            customer=field_security.scrub_text(name or "A customer", hidden),
            preview=field_security.scrub_text(c.last_message_body or "", hidden)[:140],
            at=c.last_inbound_at,
            link=f"/inbox?c={c.id}&{WS}",
        )
        for c, name in rows
    ]


@summary_router.get("/unread", response_model=SummaryOut)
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
                ~_settled(),
            )
        )
        or 0
    )
    replies = 0
    recent: list[ReplyOut] = []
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


ApiChannel = Literal["inApp", "push", "email"]
API_KEY: dict[notification_prefs.Channel, ApiChannel] = {
    "in_app": "inApp",
    "push": "push",
    "email": "email",
}
OF_API: dict[str, notification_prefs.Channel] = {v: k for k, v in API_KEY.items()}
SettingsManager = Annotated[Actor, Depends(require("settings:manage"))]


class ChannelsOut(BaseModel):
    inApp: bool
    push: bool
    # None: email is not offered for this kind.
    email: bool | None


class PrefOut(BaseModel):
    kind: str
    # What reaches you: your own choice where you made one, else the company's default.
    inApp: bool
    push: bool
    email: bool | None
    # The company's default for each channel (Janus's own where the company set none).
    companyDefault: ChannelsOut
    # The channels you chose yourself; the others follow the company's default.
    ownChoice: list[ApiChannel]
    # The channels the company keeps on for everyone: you cannot switch them off.
    locked: list[ApiChannel]


class PrefsOut(BaseModel):
    items: list[PrefOut]
    # False while every channel follows the company's defaults.
    saved: bool


class PrefIn(BaseModel):
    kind: str
    # Each channel given becomes your own choice; one left out keeps what it was.
    inApp: bool | None = None
    push: bool | None = None
    email: bool | None = None
    # Channels to return to the company's default.
    reset: list[ApiChannel] = []


class PrefsIn(BaseModel):
    items: list[PrefIn]


def _channels(values: dict[notification_prefs.Channel, bool]) -> ChannelsOut:
    return ChannelsOut(inApp=values["in_app"], push=values["push"], email=values.get("email"))


def _prefs_out(layers: notification_prefs.Layers) -> PrefsOut:
    items = []
    for kind, defaults in notification_prefs.DEFAULTS.items():
        items.append(
            PrefOut(
                kind=kind,
                inApp=layers.value(kind, "in_app"),
                push=layers.value(kind, "push"),
                email=layers.value(kind, "email") if "email" in defaults else None,
                companyDefault=_channels({c: layers.company_value(kind, c) for c in defaults}),
                ownChoice=[API_KEY[c] for c in defaults if layers.overridden(kind, c)],
                locked=[API_KEY[c] for c in defaults if layers.is_locked(kind, c)],
            )
        )
    saved = any(item.ownChoice for item in items)
    return PrefsOut(items=items, saved=saved)


def _check_kinds(kinds: set[str]) -> None:
    unknown = sorted(kinds - set(notification_prefs.KINDS))
    if unknown:
        raise ApiError(
            "unknown_notification", f"Unknown kind of notification: {', '.join(unknown)}.", 422
        )


def _given(item: "PrefIn | CompanyPrefIn") -> dict[notification_prefs.Channel, bool]:
    """The channels this item sets, offered for its kind (email is ignored where it is not)."""
    offered = notification_prefs.DEFAULTS[item.kind]
    values = {"in_app": item.inApp, "push": item.push, "email": item.email}
    return {c: v for c, v in values.items() if v is not None and c in offered}


@router.get("/preferences", response_model=PrefsOut)
async def get_preferences(actor: Reader, db: Db) -> PrefsOut:
    """What reaches you, and where, in this company: your own choices over the company's
    defaults, which are over Janus's."""
    return _prefs_out(await notification_prefs.layers(db, actor.session.tenant_id, actor.user.id))


@router.put("/preferences", response_model=PrefsOut)
async def put_preferences(data: PrefsIn, actor: Reader, db: Db) -> PrefsOut:
    """Saves your own choices: each channel given is yours from now on, each one in `reset`
    follows the company's default again. Kinds and channels left out keep what they were. A
    channel the company locked on cannot be switched off."""
    from sqlalchemy.dialects.postgresql import insert

    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    _check_kinds({item.kind for item in data.items})
    layers = await notification_prefs.layers(db, tenant_id, user_id)
    own = {kind: dict(channels) for kind, channels in layers.own.items()}
    for item in data.items:
        channels = own.setdefault(item.kind, {})
        for api_channel in item.reset:
            channels.pop(OF_API[api_channel], None)
        for channel, value in _given(item).items():
            if layers.is_locked(item.kind, channel):
                if not value:
                    raise ApiError(
                        "notification_locked",
                        "Your company keeps this one on for everyone. Ask the Owner or an admin.",
                        422,
                    )
                continue
            channels[channel] = value
    own = {kind: channels for kind, channels in own.items() if channels}
    await db.execute(
        insert(notification_prefs.UserNotificationPrefs)
        .values(tenant_id=tenant_id, user_id=user_id, prefs=own)
        .on_conflict_do_update(
            index_elements=["tenant_id", "user_id"], set_={"prefs": own, "updated_at": now()}
        )
    )
    layers.own = own
    return _prefs_out(layers)


# ── Company defaults, set by the Owner or an admin ──


class CompanyPrefOut(BaseModel):
    kind: str
    # The company's default: what everyone gets unless they choose otherwise.
    inApp: bool
    push: bool
    email: bool | None
    # Janus's own default, used where the company set none.
    janusDefault: ChannelsOut
    # Kept on for everyone: nobody can switch these off.
    locked: list[ApiChannel]
    # The channels that can be locked for this kind (the bell and the browser, never email).
    lockable: list[ApiChannel]


class CompanyPrefsOut(BaseModel):
    items: list[CompanyPrefOut]


class CompanyPrefIn(BaseModel):
    kind: str
    inApp: bool | None = None
    push: bool | None = None
    email: bool | None = None
    # The channels kept on for everyone; left out keeps the locks as they were.
    locked: list[ApiChannel] | None = None


class CompanyPrefsIn(BaseModel):
    items: list[CompanyPrefIn]


def _company_out(layers: notification_prefs.Layers) -> CompanyPrefsOut:
    items = []
    for kind, defaults in notification_prefs.DEFAULTS.items():
        items.append(
            CompanyPrefOut(
                kind=kind,
                inApp=layers.company_value(kind, "in_app"),
                push=layers.company_value(kind, "push"),
                email=layers.company_value(kind, "email") if "email" in defaults else None,
                janusDefault=_channels(dict(defaults)),
                locked=[API_KEY[c] for c in defaults if layers.is_locked(kind, c)],
                lockable=[API_KEY[c] for c in notification_prefs.LOCKABLE if c in defaults],
            )
        )
    return CompanyPrefsOut(items=items)


@router.get("/company-defaults", response_model=CompanyPrefsOut)
async def get_company_defaults(actor: SettingsManager, db: Db) -> CompanyPrefsOut:
    """The company's notification defaults: what everyone gets unless they choose otherwise."""
    return _company_out(await notification_prefs.company_layers(db, actor.session.tenant_id))


@router.put("/company-defaults", response_model=CompanyPrefsOut)
async def put_company_defaults(
    data: CompanyPrefsIn, actor: SettingsManager, db: Db, request: Request
) -> CompanyPrefsOut:
    """Changes the company's defaults. It reaches everyone who has not chosen otherwise for that
    channel; a channel locked on reaches everyone, whatever they chose."""
    from sqlalchemy.dialects.postgresql import insert

    from janus_api.audit.service import record
    from janus_api.core.deps import request_ip

    tenant_id = actor.session.tenant_id
    _check_kinds({item.kind for item in data.items})
    layers = await notification_prefs.company_layers(db, tenant_id)
    before = _company_out(layers)
    company = {kind: dict(channels) for kind, channels in layers.company.items()}
    locked = {kind: set(channels) for kind, channels in layers.locked.items()}
    for item in data.items:
        defaults = notification_prefs.DEFAULTS[item.kind]
        given = _given(item)
        if item.locked is not None:
            wanted = {OF_API[c] for c in item.locked}
            refused = sorted(
                API_KEY[c]
                for c in wanted
                if c not in notification_prefs.LOCKABLE or c not in defaults
            )
            if refused:
                raise ApiError(
                    "notification_not_lockable",
                    "Only the bell and the browser notification can be kept on for everyone.",
                    422,
                )
            if any(given.get(c) is False for c in wanted):
                raise ApiError(
                    "notification_locked_off",
                    "A channel kept on for everyone cannot be off by default.",
                    422,
                )
            locked[item.kind] = wanted
        channels = company.setdefault(item.kind, {})
        for channel, value in given.items():
            if channel in locked.get(item.kind, set()) and not value:
                raise ApiError(
                    "notification_locked_off",
                    "A channel kept on for everyone cannot be off by default.",
                    422,
                )
            # Only what differs from Janus's defaults is kept, so a later Janus default reaches
            # every company that did not choose otherwise.
            if value == defaults[channel]:
                channels.pop(channel, None)
            else:
                channels[channel] = value
    company = {kind: channels for kind, channels in company.items() if channels}
    stored_locks = {kind: sorted(channels) for kind, channels in locked.items() if channels}
    await db.execute(
        insert(notification_prefs.CompanyNotificationDefaults)
        .values(tenant_id=tenant_id, prefs=company, locked=stored_locks, updated_by=actor.user.id)
        .on_conflict_do_update(
            index_elements=["tenant_id"],
            set_={
                "prefs": company,
                "locked": stored_locks,
                "updated_by": actor.user.id,
                "updated_at": now(),
            },
        )
    )
    after = _company_out(
        notification_prefs.Layers(
            company=company, locked=notification_prefs.clean_locks(stored_locks)
        )
    )
    changes = _changes(before, after)
    if changes:
        record(
            db,
            "organization.notification_defaults_updated",
            tenant_id=tenant_id,
            user_id=actor.user.id,
            ip=request_ip(request),
            details={"changes": "; ".join(changes)[:1000]},
        )
    return after


def _changes(before: CompanyPrefsOut, after: CompanyPrefsOut) -> list[str]:
    """What changed, in words for the audit log: "Lead given to you: email on", "…: bell locked"."""
    words = {"inApp": "bell", "push": "browser", "email": "email"}
    labels = {
        "lead_assigned": "Lead given to you",
        "quote_viewed": "Quote opened",
        "quote_accepted": "Quote accepted",
        "quote_declined": "Quote declined",
        "customer_waiting": "Customer waiting for a reply",
        "email_engaged": "Email opened or clicked",
    }
    out: list[str] = []
    for old, new in zip(before.items, after.items, strict=True):
        for key, word in words.items():
            was, now_is = getattr(old, key), getattr(new, key)
            if was is not None and was != now_is:
                name = labels.get(new.kind, new.kind)
                out.append(f"{name}: {word} {'on' if now_is else 'off'}")
        for key in sorted(set(old.locked) ^ set(new.locked)):
            state = "locked" if key in new.locked else "unlocked"
            out.append(f"{labels.get(new.kind, new.kind)}: {words[key]} {state}")
    return out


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
