"""Support tickets on the server: number, status, assignee, due time, resolution and history.

Each step needs leads:read_team, the permission of the Customer Support workspace, so the people
who can open Support (owners, admins, managers) can work its tickets. Solving one needs an owner
and a solution; escalating or closing one needs a reason. Creating a ticket is
idempotent on its external key, so a retry after a dropped response books it once. Every change
writes an audit row in the same transaction.
"""

from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, cast, func, or_, select, text

from janus_api.audit import service as audit
from janus_api.auth.service import Actor, user_directory
from janus_api.business.service import enqueue_event
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import overview as crm
from janus_api.org import overview as org
from janus_api.org.overview import company_today
from janus_api.support.jobs import link
from janus_api.support.models import SupportTicket, SupportTicketEntry

router = APIRouter(prefix="/v1/support", tags=["Support"])
Work = Annotated[Actor, Depends(require("leads:read_team"))]

Status = Literal["open", "ai_handling", "waiting_customer", "escalated", "in_progress", "closed"]
AnyStatus = Literal[
    "open", "ai_handling", "waiting_customer", "escalated", "in_progress", "resolved", "closed"
]
Priority = Literal["low", "medium", "high", "urgent"]
Via = Literal["email", "phone", "whatsapp", "in_person"]
CLOSED = {"resolved", "closed"}
# How long a ticket may take, by priority, from when it is opened (or opened again): every hour
# counts, day and night. lib/support/sla.ts shows the same times.
TIME_ALLOWED = {
    "urgent": timedelta(hours=1),
    "high": timedelta(hours=4),
    "medium": timedelta(hours=8),
    "low": timedelta(hours=8),
}
STATUS_WORDS = {
    "open": "open",
    "ai_handling": "handled by AI",
    "waiting_customer": "waiting for the customer",
    "in_progress": "in progress",
}
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=80)]


class TicketCreate(BaseModel):
    external_key: str = Field(min_length=1, max_length=64)
    # Ignored: the server gives the number (next_number), so no two tickets share one.
    number: str | None = Field(default=None, max_length=20)
    subject: str = Field(min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    customer: str | None = Field(default=None, max_length=200)
    # The CRM customer it is for. Without it, the customer text links the ticket when it is
    # exactly one customer's name, email or phone.
    contact_id: str | None = Field(default=None, pattern=r"^\d{1,18}$")
    priority: Priority
    status: AnyStatus = "open"


class TicketStatusChange(BaseModel):
    status: Status
    # Why: needed to escalate a ticket, and to close one that was not resolved.
    reason: str | None = Field(default=None, max_length=300)
    # Who it is escalated to.
    to: str | None = Field(default=None, pattern=r"^\d{1,18}$")


class TicketAssign(BaseModel):
    assignee: str | None = Field(default=None, max_length=64)


class TicketResolve(BaseModel):
    """`reason` is the solution: what was done for the customer."""

    reason: str = Field(max_length=300)


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    # By email Janus sends it; the others record an answer given outside Janus.
    via: Via


class PersonOut(BaseModel):
    id: str
    name: str


class EntryOut(BaseModel):
    id: str
    kind: str
    via: str | None
    text: str
    author: str | None
    at: datetime


class ReplyOut(BaseModel):
    entry: EntryOut
    # False: this is not the live system, so the email was printed in the server log.
    delivered: bool


class TicketOut(BaseModel):
    id: str
    external_key: str
    number: str
    subject: str
    description: str | None
    customer: str | None
    contact_id: str | None
    priority: str
    status: str
    assignee: str | None
    resolution: str | None
    raised_on: date
    opened_at: datetime
    due_at: datetime
    resolved_at: datetime | None
    updated_at: datetime


class TicketCounts(BaseModel):
    """The company's tickets by where they stand, as the Tickets list's tiles count them."""

    open: int
    escalated: int
    resolved: int
    late: int


def _out(row: SupportTicket) -> TicketOut:
    return TicketOut(
        id=str(row.id),
        external_key=row.external_key,
        number=row.number,
        subject=row.subject,
        description=row.description,
        customer=row.customer,
        contact_id=str(row.contact_id) if row.contact_id else None,
        priority=row.priority,
        status=row.status,
        assignee=row.assignee,
        resolution=row.resolution,
        raised_on=row.raised_on,
        opened_at=row.opened_at,
        due_at=row.due_at,
        resolved_at=row.resolved_at,
        updated_at=row.updated_at,
    )


async def _ticket(db: Db, tenant_id: int, key: str, *, lock: bool = False) -> SupportTicket:
    query = select(SupportTicket).where(
        SupportTicket.tenant_id == tenant_id, SupportTicket.external_key == key
    )
    if lock:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        raise ApiError("not_found", "Ticket not found.", 404)
    return row


def _log(db: Db, row: SupportTicket, actor: Actor, text_: str, kind: str = "event") -> None:
    """A line in the ticket's history, in the same transaction as the step."""
    db.add(
        SupportTicketEntry(
            tenant_id=row.tenant_id,
            ticket_id=row.id,
            kind=kind,
            body=text_,
            author_id=actor.user.id,
        )
    )
    row.updated_at = now()


async def _give(db: Db, row: SupportTicket, to: int, actor: Actor, body: str) -> None:
    """Tells someone a ticket is theirs now."""
    await crm.ticket_notice(
        db,
        row.tenant_id,
        to,
        f"Ticket {row.number} is yours",
        link(row),
        body=body,
        record_id=row.id,
        actor_id=actor.user.id,
    )


def _written(value: str | None, what: str) -> str:
    said = (value or "").strip()
    if len(said) < 3:
        raise ApiError("reason_required", what, 422)
    return said


async def next_number(db: Db, tenant_id: int) -> str:
    """The company's next ticket number, one above its highest (#1001 for the first). Taken under
    a lock per company, so two tickets opened at once never get the same one."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"support-ticket-number:{tenant_id}"},
    )
    digits = func.nullif(func.regexp_replace(SupportTicket.number, r"\D", "", "g"), "")
    top = await db.scalar(
        select(func.max(cast(digits, BigInteger))).where(SupportTicket.tenant_id == tenant_id)
    )
    return f"#{max(int(top or 0), 1000) + 1}"


@router.get("/tickets", response_model=list[TicketOut])
async def list_tickets(
    actor: Work,
    db: Db,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after_id: Annotated[int | None, Query(ge=0)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    status: AnyStatus | None = None,
    urgent: bool = False,
) -> list[TicketOut]:
    """The company's tickets, newest first, a page at a time (after_id 0 is the first page).
    `q` finds the issue, number or customer; `urgent` keeps open urgent and high-priority ones,
    the tickets the Business Overview counts. X-Total-Count is every match."""
    where = [SupportTicket.tenant_id == actor.session.tenant_id]
    if status is not None:
        where.append(SupportTicket.status == status)
    if urgent:
        where += [
            SupportTicket.status.not_in(CLOSED),
            SupportTicket.priority.in_(("urgent", "high")),
        ]
    if q and q.strip():
        like = f"%{q.strip()}%"
        where.append(
            or_(
                SupportTicket.subject.ilike(like),
                SupportTicket.number.ilike(like),
                SupportTicket.customer.ilike(like),
            )
        )
    total = await db.scalar(select(func.count(SupportTicket.id)).where(*where))
    response.headers["X-Total-Count"] = str(total or 0)
    query = select(SupportTicket).where(*where).order_by(SupportTicket.id.desc()).limit(limit)
    if after_id:
        query = query.where(SupportTicket.id < after_id)
    rows = await db.scalars(query)
    return [_out(row) for row in rows.all()]


@router.get("/people", response_model=list[PersonOut])
async def support_people(actor: Work, db: Db) -> list[PersonOut]:
    """Everyone who works tickets, so can be given an escalated one."""
    team = await org.holders(db, actor.session.tenant_id, "leads:read_team")
    return [PersonOut(id=str(user_id), name=name) for user_id, name in team.items()]


@router.get("/tickets/summary", response_model=TicketCounts)
async def ticket_counts(actor: Work, db: Db) -> TicketCounts:
    count = func.count(SupportTicket.id)
    open_, escalated, resolved, late = (
        await db.execute(
            select(
                count.filter(SupportTicket.status.in_(("open", "in_progress"))),
                count.filter(SupportTicket.status == "escalated"),
                count.filter(SupportTicket.status.in_(CLOSED)),
                count.filter(
                    SupportTicket.status.not_in(CLOSED), SupportTicket.due_at <= func.now()
                ),
            ).where(SupportTicket.tenant_id == actor.session.tenant_id)
        )
    ).one()
    return TicketCounts(open=open_, escalated=escalated, resolved=resolved, late=late)


@router.post("/tickets", response_model=TicketOut, status_code=201)
async def create_ticket(
    data: TicketCreate, actor: Work, db: Db, request: Request, response: Response
) -> TicketOut:
    tenant_id = actor.session.tenant_id
    existing = await db.scalar(
        select(SupportTicket).where(
            SupportTicket.tenant_id == tenant_id, SupportTicket.external_key == data.external_key
        )
    )
    if existing is not None:
        # A retry of a ticket already booked returns it as it is.
        response.status_code = 200
        return _out(existing)
    customer = (data.customer or "").strip() or None
    contact_id = int(data.contact_id) if data.contact_id else None
    if contact_id is not None and not await crm.customer_exists(db, tenant_id, contact_id):
        raise ApiError("customer_not_found", "That customer is not in this company.", 422)
    if contact_id is not None and await crm.erased_customers(db, tenant_id, {contact_id}):
        # A screen still holding the customer from before the erasure must not write them back.
        raise ApiError(
            "customer_erased",
            "This customer's details were erased on their request, so no ticket can be opened"
            " for them.",
            422,
        )
    if contact_id is None and customer:
        contact_id = await crm.customer_named(db, tenant_id, customer)
    opened = now()
    row = SupportTicket(
        tenant_id=tenant_id,
        external_key=data.external_key,
        number=await next_number(db, tenant_id),
        subject=data.subject.strip(),
        description=(data.description or "").strip() or None,
        customer=customer,
        contact_id=contact_id,
        priority=data.priority,
        status=data.status,
        opened_by=actor.user.id,
        raised_on=await company_today(db, tenant_id),
        opened_at=opened,
        due_at=opened + TIME_ALLOWED[data.priority],
        # A ticket a screen already closed before the server had it.
        resolved_at=opened if data.status in CLOSED else None,
        updated_at=opened,
    )
    db.add(row)
    await db.flush()
    audit.record(
        db,
        "support.ticket_created",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"ticket": row.number, "priority": data.priority},
    )
    await enqueue_event(db, tenant_id, "ticket_created", {"ticket_id": row.id})
    return _out(row)


@router.post("/tickets/{key}/status", response_model=TicketOut)
async def change_status(
    key: str, data: TicketStatusChange, actor: Work, db: Db, request: Request
) -> TicketOut:
    tenant_id = actor.session.tenant_id
    row = await _ticket(db, tenant_id, key, lock=True)
    was = row.status
    if data.status == "escalated":
        reason = _written(data.reason, "Say why it is escalated.")
        if data.to is None:
            raise ApiError("escalate_to", "Choose who it is escalated to.", 422)
        team = await org.holders(db, tenant_id, "leads:read_team")
        if int(data.to) not in team:
            raise ApiError("not_on_team", "Choose someone who works support tickets.", 422)
        row.assignee = data.to
        _log(db, row, actor, f"Escalated to {team[int(data.to)]}: {reason}")
        await _give(db, row, int(data.to), actor, f"Escalated: {reason}")
    elif data.status == "closed" and was != "closed":
        if was == "resolved":
            _log(db, row, actor, "Closed")
        else:
            reason = _written(data.reason, "Say why it is closed without a solution.")
            _log(db, row, actor, f"Closed without a solution: {reason}")
            row.resolution = reason
    elif data.status != was:
        _log(db, row, actor, f"Marked as {STATUS_WORDS.get(data.status, data.status)}")
    row.status = data.status
    if data.status == "closed":
        row.resolved_at = row.resolved_at or now()
    elif was in CLOSED:
        # Opened again: it gets its time afresh, and can be late again.
        row.resolved_at, row.late_alerted_at = None, None
        row.due_at = now() + TIME_ALLOWED[row.priority]
    await db.flush()
    audit.record(
        db,
        "support.ticket_status_changed",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"ticket": row.number, "status": data.status},
    )
    return _out(row)


@router.post("/tickets/{key}/assign", response_model=TicketOut)
async def assign_ticket(
    key: str, data: TicketAssign, actor: Work, db: Db, request: Request
) -> TicketOut:
    tenant_id = actor.session.tenant_id
    row = await _ticket(db, tenant_id, key, lock=True)
    if data.assignee != row.assignee:
        to = int(data.assignee) if data.assignee and data.assignee.isdigit() else None
        person = (await user_directory(db, [to])).get(to) if to else None
        if data.assignee:
            _log(db, row, actor, f"Assigned to {person.name if person else 'a teammate'}")
        else:
            _log(db, row, actor, "Left without an owner")
        # Only someone who can open it is told.
        if to is not None and to in await org.holders(db, tenant_id, "leads:read_team"):
            await _give(db, row, to, actor, row.subject)
    row.assignee = data.assignee
    await db.flush()
    audit.record(
        db,
        "support.ticket_assigned",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"ticket": row.number, "assignee": data.assignee or "unassigned"},
    )
    return _out(row)


@router.post("/tickets/{key}/resolve", response_model=TicketOut)
async def resolve_ticket(
    key: str, data: TicketResolve, actor: Work, db: Db, request: Request
) -> TicketOut:
    tenant_id = actor.session.tenant_id
    row = await _ticket(db, tenant_id, key, lock=True)
    if row.status in CLOSED:
        raise ApiError("already_resolved", "This ticket is already resolved or closed.", 409)
    solution = _written(data.reason, "Write what solved it.")
    if not row.assignee:
        raise ApiError("no_owner", "Assign the ticket to someone before resolving it.", 409)
    row.status = "resolved"
    row.resolution = solution
    row.resolved_at = now()
    _log(db, row, actor, solution, "solution")
    await db.flush()
    audit.record(
        db,
        "support.ticket_resolved",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"ticket": row.number},
    )
    return _out(row)


async def _entries_out(db: Db, rows: list[SupportTicketEntry]) -> list[EntryOut]:
    people = await user_directory(db, sorted({r.author_id for r in rows if r.author_id}))
    return [
        EntryOut(
            id=str(r.id),
            kind=r.kind,
            via=r.via,
            text=r.body,
            author=people[r.author_id].name if r.author_id in people else None,
            at=r.created_at,
        )
        for r in rows
    ]


@router.get("/tickets/{key}/history", response_model=list[EntryOut])
async def ticket_history(key: str, actor: Work, db: Db) -> list[EntryOut]:
    """Its notes, replies, solution and every step, oldest first, from when it was opened."""
    tenant_id = actor.session.tenant_id
    ticket = await _ticket(db, tenant_id, key)
    rows = await db.scalars(
        select(SupportTicketEntry)
        .where(SupportTicketEntry.tenant_id == tenant_id, SupportTicketEntry.ticket_id == ticket.id)
        .order_by(SupportTicketEntry.id.desc())
        .limit(500)
    )
    opener = (await user_directory(db, [ticket.opened_by])).get(ticket.opened_by)
    opened = EntryOut(
        id="opened",
        kind="event",
        via=None,
        text="Opened the ticket",
        author=opener.name if opener else None,
        at=ticket.opened_at,
    )
    return [opened, *await _entries_out(db, list(rows.all())[::-1])]


async def _said(db: Db, tenant_id: int, key: str) -> SupportTicketEntry | None:
    """The entry this request already wrote, when it is a retry."""
    row: SupportTicketEntry | None = await db.scalar(
        select(SupportTicketEntry).where(
            SupportTicketEntry.tenant_id == tenant_id, SupportTicketEntry.idempotency_key == key
        )
    )
    return row


async def _write(
    db: Db, row: SupportTicket, actor: Actor, kind: str, via: str | None, said: str, key: str
) -> SupportTicketEntry:
    entry = SupportTicketEntry(
        tenant_id=row.tenant_id,
        ticket_id=row.id,
        kind=kind,
        via=via,
        body=said,
        author_id=actor.user.id,
        idempotency_key=key,
    )
    db.add(entry)
    row.updated_at = now()
    await db.flush()
    await db.refresh(entry, ["created_at"])
    return entry


@router.post("/tickets/{key}/notes", response_model=EntryOut, status_code=201)
async def add_note(
    key: str, data: NoteIn, actor: Work, db: Db, request: Request, idempotency_key: IdempotencyKey
) -> EntryOut:
    """An internal note: the team reads it, the customer never does."""
    tenant_id = actor.session.tenant_id
    row = await _ticket(db, tenant_id, key, lock=True)
    entry = await _said(db, tenant_id, idempotency_key)
    if entry is None:
        said = _written(data.text, "Write the note first.")
        entry = await _write(db, row, actor, "note", None, said, idempotency_key)
        audit.record(
            db,
            "support.ticket_note_added",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            ip=request_ip(request),
            details={"ticket": row.number},
        )
    return (await _entries_out(db, [entry]))[0]


@router.post("/tickets/{key}/replies", response_model=ReplyOut, status_code=201)
async def reply(
    key: str, data: ReplyIn, actor: Work, db: Db, request: Request, idempotency_key: IdempotencyKey
) -> ReplyOut:
    """An answer to the customer: emailed from the company's mailbox, or the record of one given
    by phone, WhatsApp or in person."""
    tenant_id = actor.session.tenant_id
    row = await _ticket(db, tenant_id, key, lock=True)
    entry = await _said(db, tenant_id, idempotency_key)
    delivered = True
    if entry is None:
        said = _written(data.text, "Write the reply first.")
        if data.via == "email":
            if "leads:write" not in actor.permissions:
                raise ApiError("forbidden", "Your role cannot email customers.", 403)
            if row.contact_id is None:
                raise ApiError("no_customer", "This ticket is not linked to a customer.", 409)
            delivered = await crm.email_reply(
                db,
                tenant_id,
                row.contact_id,
                subject=f"Re: {row.subject} ({row.number})",
                text=said,
                sender_id=actor.user.id,
                client_key=f"ticket-{idempotency_key}",
            )
        entry = await _write(db, row, actor, "reply", data.via, said, idempotency_key)
        audit.record(
            db,
            "support.ticket_replied",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            ip=request_ip(request),
            details={"ticket": row.number, "via": data.via},
        )
    return ReplyOut(entry=(await _entries_out(db, [entry]))[0], delivered=delivered)
