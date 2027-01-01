"""CRM activity tracking: calls, meetings, emails, tasks and notes on leads, deals and contacts.

Unified task center — every follow-up, call, meeting and task goes here.  Lead
follow-ups are activities with source='follow_up'; the legacy
leads.next_follow_up_on is derived from the earliest open activity, by the database (migration
0533), so tasks made anywhere (automations, booking links, calls, AI) keep it.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    func,
    literal_column,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from janus_api.audit.service import customer_named, record
from janus_api.auth.models import User
from janus_api.calendars.service import activity_changed as calendar_changed
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import background, crm_access, field_security, schemas
from janus_api.crm.analytics import CONNECTED_OUTCOMES
from janus_api.crm.models import Activity, Contact, Deal, Lead
from janus_api.crm.service import not_contacted_where, visible_owners

IST = timezone(timedelta(hours=5, minutes=30))


def _ist_today() -> datetime:
    """Start of today in IST, as a UTC datetime."""
    n = datetime.now(IST)
    return datetime(n.year, n.month, n.day, tzinfo=IST).astimezone(UTC)


async def check_assignable(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], assignee: int
) -> None:
    """Who may give a task to whom.

    The assignee must be an active member of this company. Anyone may take a task themselves;
    giving it to someone else needs team or company reach, and the person must be within it.
    """
    from janus_api.org.service import membership

    try:
        await membership(db, assignee, tenant_id)
    except ApiError as error:
        raise ApiError("not_in_company", "That person is not in this company.", 422) from error
    if assignee == user_id:
        return
    if not {"leads:read_team", "leads:read_all"} & set(permissions):
        raise ApiError("forbidden", "Only managers can give tasks to others.", 403)
    owners = await visible_owners(db, tenant_id, user_id, permissions)
    if owners is not None and assignee not in owners:
        raise ApiError("forbidden", "That person is not in your team.", 403)


async def _linked(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    lead_id: int | None,
    deal_id: int | None,
    contact_id: int | None,
) -> tuple[Lead | None, Deal | None]:
    """The lead, deal and customer an activity is about, each one this person may see (else 404).
    A customer counts as seen when one of their leads is."""
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions)
    lead = deal = None
    if lead_id is not None:
        lead = await db.scalar(select(Lead).where(*scope.leads(), Lead.id == lead_id))
        if lead is None:
            raise ApiError("not_found", "Lead not found.", 404)
    if deal_id is not None:
        deal = await db.scalar(select(Deal).where(*scope.deals(), Deal.id == deal_id))
        if deal is None:
            raise ApiError("not_found", "Deal not found.", 404)
    if contact_id is not None:
        seen = await db.scalar(
            select(Contact.id).where(
                Contact.tenant_id == tenant_id,
                Contact.id == contact_id,
                Contact.id.in_(select(Lead.contact_id).where(*scope.leads())),
            )
        )
        if seen is None:
            raise ApiError("not_found", "Customer not found.", 404)
    return lead, deal


async def _new_text(
    db: AsyncSession,
    tenant_id: int,
    data: schemas.ActivityIn,
    lead: Lead | None,
    deal: Deal | None,
    contact_id: int | None,
) -> dict[str, str]:
    """A new activity's subject, description and location. Text made from a name this person was
    shown with hidden values ("Call with Ravi (phone hidden)") takes the stored name of the
    customer or deal it is for (`field_security.kept_in_new`)."""
    texts = {
        "subject": data.subject.strip(),
        "description": data.description.strip(),
        "location": data.location.strip(),
    }
    hidden = field_security.current().hidden
    if not any(field_security.as_shown(t, hidden) for t in texts.values()):
        return texts
    leads = [i for i in (lead.id if lead else None, deal.lead_id if deal else None) if i]
    contacts = select(Contact.name, Contact.company).where(
        Contact.tenant_id == tenant_id,
        or_(
            Contact.id == contact_id,
            Contact.id.in_(select(Lead.contact_id).where(Lead.id.in_(leads))),
        ),
    )
    sources = [deal.name if deal else None]
    for name, company in (await db.execute(contacts)).all():
        sources += [name, company]
    return {k: field_security.kept_in_new(k, t, sources, hidden) for k, t in texts.items()}


def _follow_due(a: Activity, old_due: datetime | None) -> None:
    """When the due time moves, the reminder moves with it (same time before) and is sent again."""
    if a.remind_at is None:
        return
    if old_due is None or a.due_at is None:
        a.remind_at = None
    else:
        a.remind_at = a.remind_at + (a.due_at - old_due)
    a.reminded_at = None


def _check_reminder(due_at: datetime | None, remind_at: datetime | None) -> None:
    if remind_at is None:
        return
    if due_at is None:
        raise ApiError("reminder_needs_due", "Set when it is due to be reminded of it.", 422)
    if remind_at > due_at:
        raise ApiError("reminder_after_due", "A reminder must come before it is due.", 422)


def ist_day_start(day: date) -> datetime:
    """Midnight at the start of an India day, as a UTC datetime."""
    return datetime(day.year, day.month, day.day, tzinfo=IST).astimezone(UTC)


def _ist_tomorrow() -> datetime:
    return _ist_today() + timedelta(days=1)


def _ist_week_end() -> datetime:
    """End of "this week" in India: the coming Monday 00:00. On a Sunday the week ahead is the
    one people mean, so it runs to the Monday after next and tomorrow is not "later"."""
    today_ist = _ist_today()
    weekday = datetime.now(IST).weekday()
    days = 8 if weekday == 6 else 7 - weekday
    return today_ist + timedelta(days=days)


def _out(
    a: Activity,
    owner_name: str | None = None,
    contact_name: str | None = None,
    contact_phone: str | None = None,
    lead_name: str | None = None,
    deal_name: str | None = None,
    assignee_name: str | None = None,
) -> schemas.ActivityOut:
    subject, description = field_security.task_text(a)
    return schemas.ActivityOut(
        id=str(a.id),
        kind=a.kind,
        subject=subject,
        description=description,
        leadId=str(a.lead_id) if a.lead_id else None,
        leadName=lead_name,
        dealId=str(a.deal_id) if a.deal_id else None,
        dealName=deal_name,
        contactId=str(a.contact_id) if a.contact_id else None,
        contactName=contact_name,
        contactPhone=contact_phone,
        ownerId=str(a.owner_id) if a.owner_id else None,
        ownerName=owner_name,
        assignedTo=str(a.assigned_to) if a.assigned_to else None,
        assigneeName=assignee_name,
        createdBy=str(a.created_by) if a.created_by else None,
        completedBy=str(a.completed_by) if a.completed_by else None,
        dueAt=a.due_at,
        allDay=a.all_day,
        completedAt=a.completed_at,
        outcome=a.outcome,
        outcomeNote=a.outcome_note,
        durationSeconds=a.duration_seconds,
        priority=a.priority,
        source=a.source,
        rescheduleCount=a.reschedule_count,
        remindAt=a.remind_at,
        nextActivityId=str(a.next_activity_id) if a.next_activity_id else None,
        crmId=str(a.crm_id) if a.crm_id else None,
        location=a.location,
        createdAt=a.created_at,
    )


def _base_query() -> tuple[
    Select[Any], type[User], type[User], type[Contact], type[Lead], type[Deal]
]:
    """Shared base SELECT with joins for names."""
    owner = aliased(User, flat=True)
    assignee = aliased(User, flat=True)
    c = aliased(Contact, flat=True)
    lead_alias = aliased(Lead, flat=True)
    d = aliased(Deal, flat=True)
    return (
        (
            select(
                Activity,
                owner.name.label("owner_name"),
                c.name.label("contact_name"),
                c.phone_e164.label("contact_phone"),
                lead_alias.requirement.label("lead_name"),
                d.name.label("deal_name"),
                assignee.name.label("assignee_name"),
            )
            .outerjoin(owner, owner.id == Activity.owner_id)
            .outerjoin(assignee, assignee.id == Activity.assigned_to)
            .outerjoin(c, and_(c.id == Activity.contact_id, c.tenant_id == Activity.tenant_id))
            .outerjoin(
                lead_alias,
                and_(lead_alias.id == Activity.lead_id, lead_alias.tenant_id == Activity.tenant_id),
            )
            .outerjoin(d, and_(d.id == Activity.deal_id, d.tenant_id == Activity.tenant_id))
        ),
        owner,
        assignee,
        c,
        lead_alias,
        d,
    )


# The outcome only close_follow_ups gives (not an ActivityOutcome a person may send), so a task
# someone marked cancelled and then deleted is deleted, not withdrawn.
WITHDRAWN = "withdrawn"


def withdrawn() -> ColumnElement[bool]:
    """Tasks Janus withdrew (close_follow_ups) when their deal or lead was decided: kept, not
    done, outcome WITHDRAWN, so their owner can find and reopen them."""
    return and_(
        Activity.deleted_at.is_not(None),
        Activity.completed_at.is_(None),
        Activity.outcome == WITHDRAWN,
    )


def _apply_scope(
    query: Select[Any], tenant_id: int, owners: list[int] | None, *, gone: bool = False
) -> Select[Any]:
    """Filter by tenant and optionally by visible owner set; `gone`: the withdrawn ones."""
    query = query.where(Activity.tenant_id == tenant_id)
    query = query.where(withdrawn() if gone else Activity.deleted_at.is_(None))
    if owners is not None:
        query = query.where(Activity.assigned_to.in_(owners))
    return query


def _apply_bucket(query: Select[Any], bucket: str | None) -> Select[Any]:
    """Server-side IST bucket filtering."""
    if not bucket:
        return query
    today_start = _ist_today()
    tomorrow_start = _ist_tomorrow()
    week_end = _ist_week_end()

    if bucket == "overdue":
        query = query.where(Activity.completed_at.is_(None), Activity.due_at < today_start)
    elif bucket == "today":
        query = query.where(
            Activity.completed_at.is_(None),
            Activity.due_at >= today_start,
            Activity.due_at < tomorrow_start,
        )
    elif bucket == "upcoming":
        query = query.where(
            Activity.completed_at.is_(None),
            Activity.due_at >= tomorrow_start,
            Activity.due_at < week_end,
        )
    elif bucket == "later":
        query = query.where(Activity.completed_at.is_(None), Activity.due_at >= week_end)
    elif bucket == "no_date":
        query = query.where(Activity.completed_at.is_(None), Activity.due_at.is_(None))
    elif bucket == "done":
        query = query.where(Activity.completed_at.is_not(None))
    elif bucket == "open":
        # Every one not done yet, whenever due (the public API's done=false).
        query = query.where(Activity.completed_at.is_(None))
    return query


@dataclass(frozen=True)
class ActivityFilters:
    """What a list of activities is narrowed to; the page and its total share it."""

    scope: str = "mine"
    bucket: str | None = None
    from_date: datetime | None = None
    to_date: datetime | None = None
    assignee_id: int | None = None
    contact_id: int | None = None
    lead_id: int | None = None
    deal_id: int | None = None
    kind: str | None = None
    crm_id: int | None = None
    q: str | None = None
    # False leaves out the task Janus writes for a recorded browser call (calls/recording.py):
    # the customer's Calls card lists that call itself, so it would be counted twice.
    browser_calls: bool = True


async def _matching(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    f: ActivityFilters,
    query: Select[Any],
) -> Select[Any]:
    """`query` narrowed to the activities this person may see that match `f`."""
    if f.scope == "mine":
        owners: list[int] | None = [user_id]
    else:
        # team and all: every owner this person may see (None: the whole company).
        owners = await visible_owners(db, tenant_id, user_id, permissions)

    query = _apply_scope(query, tenant_id, owners, gone=f.bucket == "withdrawn")
    # Only workspaces this person may see; a workspace they may not see is a 404.
    workspaces = await crm_access.crm_scope(db, tenant_id, user_id, permissions, f.crm_id)
    query = query.where(*workspaces.workspace(Activity.crm_id))
    query = _apply_bucket(query, f.bucket)

    if f.assignee_id is not None:
        query = query.where(Activity.assigned_to == f.assignee_id)
    if f.contact_id is not None:
        query = query.where(Activity.contact_id == f.contact_id)
    if f.lead_id is not None:
        query = query.where(Activity.lead_id == f.lead_id)
    if f.deal_id is not None:
        query = query.where(Activity.deal_id == f.deal_id)
    if f.kind is not None:
        query = query.where(Activity.kind == f.kind)
    if f.crm_id is not None:
        query = query.where(Activity.crm_id == f.crm_id)
    # Calendar range: activities due on these India days, both included.
    if f.from_date is not None:
        query = query.where(Activity.due_at >= f.from_date)
    if f.to_date is not None:
        query = query.where(Activity.due_at < f.to_date)
    if f.q:
        subject = field_security.task_text_column(Activity, "subject")
        query = query.where(field_security.text_like(subject, f"%{f.q}%"))
    if not f.browser_calls:
        from janus_api.callintel.models import CallRecording

        query = query.where(
            ~select(CallRecording.id)
            .where(
                CallRecording.tenant_id == Activity.tenant_id,
                CallRecording.activity_id == Activity.id,
                CallRecording.source == "browser",
            )
            .exists()
        )
    return query


async def count_activities(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], f: ActivityFilters
) -> int:
    """How many activities match `f` in all, for the list's X-Total-Count."""
    query = select(func.count()).select_from(Activity)
    total = await db.scalar(await _matching(db, tenant_id, user_id, permissions, f, query))
    return int(total or 0)


async def list_activities(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    *,
    scope: str = "mine",
    bucket: str | None = None,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
    assignee_id: int | None = None,
    contact_id: int | None = None,
    lead_id: int | None = None,
    deal_id: int | None = None,
    kind: str | None = None,
    crm_id: int | None = None,
    q: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
) -> list[schemas.ActivityOut]:
    f = ActivityFilters(
        scope=scope,
        bucket=bucket,
        from_date=from_date,
        to_date=to_date,
        assignee_id=assignee_id,
        contact_id=contact_id,
        lead_id=lead_id,
        deal_id=deal_id,
        kind=kind,
        crm_id=crm_id,
        q=q,
    )
    return await activity_page(db, tenant_id, user_id, permissions, f, limit=limit, cursor=cursor)


async def activity_page(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    f: ActivityFilters,
    *,
    limit: int = 50,
    cursor: str | None = None,
) -> list[schemas.ActivityOut]:
    q_base, *_ = _base_query()
    q_base = await _matching(db, tenant_id, user_id, permissions, f, q_base)

    # Keyset pagination on (due_at NULLS LAST, id); "done" pages on (completed_at DESC, id DESC).
    # The cursor is "<iso timestamp or null>,<id>" taken from the last row of the previous page.
    c_ts, c_id = _parse_cursor(cursor) if cursor else (None, None)
    if f.bucket == "done":
        q_base = q_base.order_by(Activity.completed_at.desc(), Activity.id.desc())
        if c_id is not None and c_ts is not None:
            q_base = q_base.where(
                or_(
                    Activity.completed_at < c_ts,
                    and_(Activity.completed_at == c_ts, Activity.id < c_id),
                )
            )
    else:
        q_base = q_base.order_by(Activity.due_at.asc().nulls_last(), Activity.id.asc())
        if c_id is not None:
            if c_ts is None:
                q_base = q_base.where(Activity.due_at.is_(None), Activity.id > c_id)
            else:
                q_base = q_base.where(
                    or_(
                        Activity.due_at > c_ts,
                        and_(Activity.due_at == c_ts, Activity.id > c_id),
                        Activity.due_at.is_(None),
                    )
                )

    rows = (await db.execute(q_base.limit(limit))).all()
    out = [
        _out(a, oname, cname, cphone, lname, dname, aname)
        for a, oname, cname, cphone, lname, dname, aname in rows
    ]
    return await _with_recordings(db, tenant_id, out)


async def _with_recordings(
    db: AsyncSession, tenant_id: int, items: list[schemas.ActivityOut]
) -> list[schemas.ActivityOut]:
    """Call activities with a recording carry its status (callintel), for the chip and the view."""
    from janus_api.callintel.models import WORKING, CallRecording
    from janus_api.callintel.service import STATUS_WORDS

    calls = [int(i.id) for i in items if i.kind == "call"]
    if not calls:
        return items
    found = {
        int(activity): (int(rid), str(status))
        for activity, rid, status in (
            await db.execute(
                select(CallRecording.activity_id, CallRecording.id, CallRecording.status).where(
                    CallRecording.tenant_id == tenant_id, CallRecording.activity_id.in_(calls)
                )
            )
        ).all()
    }
    for item in items:
        if int(item.id) in found:
            rid, status = found[int(item.id)]
            item.recording = schemas.ActivityRecording(
                id=str(rid),
                status=status,
                statusLabel=STATUS_WORDS.get(status, status),
                working=status in WORKING,
            )
    return items


def _parse_cursor(cursor: str) -> tuple[datetime | None, int]:
    """Read "<iso timestamp or null>,<id>"; a malformed cursor is the caller's error, not a 500."""
    ts_text, sep, id_text = cursor.rpartition(",")
    try:
        if not sep:
            raise ValueError(cursor)
        row_id = int(id_text)
        if ts_text in ("", "null"):
            return None, row_id
        stamp = datetime.fromisoformat(ts_text.replace("Z", "+00:00"))
    except ValueError as error:
        raise ApiError(
            "invalid_cursor", "This page link is not valid. Reload the list.", 422
        ) from error
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp, row_id


async def activity_summary(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    *,
    scope: str = "mine",
    crm_id: int | None = None,
) -> schemas.ActivitySummaryOut:
    if crm_id is not None:
        # A workspace this person may not see is "not found".
        await crm_access.crm_scope(db, tenant_id, user_id, permissions, crm_id)
    owners: list[int] | None
    if scope == "mine":
        owners = [user_id]
    else:
        owners = await visible_owners(db, tenant_id, user_id, permissions)

    today_start = _ist_today()
    tomorrow_start = _ist_tomorrow()
    week_end = _ist_week_end()

    base = select(Activity).where(Activity.tenant_id == tenant_id, Activity.deleted_at.is_(None))
    if owners is not None:
        base = base.where(Activity.assigned_to.in_(owners))
    if crm_id is not None:
        base = base.where(Activity.crm_id == crm_id)

    bucket_expr = case(
        (Activity.completed_at.is_not(None), literal_column("'done'")),
        (Activity.due_at.is_(None), literal_column("'no_date'")),
        (Activity.due_at < today_start, literal_column("'overdue'")),
        (Activity.due_at < tomorrow_start, literal_column("'today'")),
        (Activity.due_at < week_end, literal_column("'upcoming'")),
        else_=literal_column("'later'"),
    )
    rows = (
        await db.execute(
            select(bucket_expr.label("bucket"), func.count(Activity.id))
            .where(
                Activity.tenant_id == tenant_id,
                Activity.deleted_at.is_(None),
                *([Activity.assigned_to.in_(owners)] if owners is not None else []),
                *([Activity.crm_id == crm_id] if crm_id is not None else []),
            )
            .group_by(literal_column("bucket"))
        )
    ).all()
    counts = {r[0]: r[1] for r in rows}

    done_today = (
        await db.scalar(
            select(func.count(Activity.id)).where(
                Activity.tenant_id == tenant_id,
                Activity.deleted_at.is_(None),
                Activity.completed_at >= today_start,
                Activity.completed_at < tomorrow_start,
                *([Activity.assigned_to.in_(owners)] if owners is not None else []),
                *([Activity.crm_id == crm_id] if crm_id is not None else []),
            )
        )
        or 0
    )

    return schemas.ActivitySummaryOut(
        overdue=counts.get("overdue", 0),
        today=counts.get("today", 0),
        upcoming=counts.get("upcoming", 0),
        later=counts.get("later", 0),
        noDate=counts.get("no_date", 0),
        doneToday=done_today,
    )


async def analysis(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    *,
    scope: str = "mine",
    crm_id: int | None = None,
    days: int = 30,
) -> schemas.ActivityAnalysisOut:
    """How follow-through went over the last `days`, counted in the database over everything this
    person may see (not one page of rows).

    Due in the period: planned work whose due time fell in it and has passed. Of those, done on
    time (by the end of its due day in India), done late, or still open (missed). Logged notes and
    calls that were never planned do not count as due work.
    """
    scope_ = await crm_access.crm_scope(db, tenant_id, user_id, permissions, crm_id)
    filters: list[Any] = [*scope_.activities()]
    if scope == "mine":
        filters.append(Activity.assigned_to == user_id)
    if crm_id is not None:
        filters.append(Activity.crm_id == crm_id)
    start = _ist_today() - timedelta(days=days - 1)
    ts = now()
    due_day_end = func.date_trunc("day", func.timezone("Asia/Kolkata", Activity.due_at)) + text(
        "interval '1 day'"
    )
    done_local = func.timezone("Asia/Kolkata", Activity.completed_at)
    planned = and_(
        Activity.due_at.is_not(None),
        Activity.due_at >= start,
        Activity.due_at < ts,
        Activity.kind != "note",
    )
    on_time = and_(Activity.completed_at.is_not(None), done_local < due_day_end)
    row = (
        await db.execute(
            select(
                func.count(Activity.id).filter(planned),
                func.count(Activity.id).filter(planned, on_time),
                func.count(Activity.id).filter(planned, Activity.completed_at.is_not(None)),
                func.count(Activity.id).filter(planned, Activity.completed_at.is_(None)),
                func.coalesce(func.avg(Activity.reschedule_count).filter(planned), 0),
                func.count(Activity.id).filter(
                    Activity.kind == "call", Activity.completed_at >= start
                ),
                func.count(Activity.id).filter(
                    Activity.kind == "call",
                    Activity.completed_at >= start,
                    Activity.outcome.in_(CONNECTED_OUTCOMES),
                ),
                func.count(Activity.id).filter(Activity.completed_at >= start),
            ).where(*filters)
        )
    ).one()
    due, done_on_time, done, missed, avg_res, calls, connected, done_all = row
    kinds = (
        await db.execute(
            select(
                Activity.kind,
                func.count(Activity.id).filter(planned),
                func.count(Activity.id).filter(planned, Activity.completed_at.is_not(None)),
                func.count(Activity.id).filter(Activity.completed_at >= start),
            )
            .where(*filters)
            .group_by(Activity.kind)
        )
    ).all()
    priorities: dict[str, int] = {
        str(p): int(n)
        for p, n in (
            await db.execute(
                select(Activity.priority, func.count(Activity.id))
                .where(*filters, Activity.completed_at.is_(None))
                .group_by(Activity.priority)
            )
        ).all()
    }

    def pct(part: int, whole: int) -> int:
        return round(100 * part / whole) if whole else 0

    return schemas.ActivityAnalysisOut(
        days=days,
        due=int(due),
        doneOnTime=int(done_on_time),
        doneLate=int(done) - int(done_on_time),
        missed=int(missed),
        onTimePct=pct(int(done_on_time), int(due)),
        completionPct=pct(int(done), int(due)),
        avgReschedules=round(float(avg_res), 1),
        callsLogged=int(calls),
        callsConnected=int(connected),
        connectPct=pct(int(connected), int(calls)),
        doneTotal=int(done_all),
        byKind=[
            schemas.ActivityKindStat(kind=k, due=int(d), done=int(dn), logged=int(lg))
            for k, d, dn, lg in kinds
        ],
        openByPriority={p: int(priorities.get(p, 0)) for p in ("high", "normal", "low")},
    )


async def team_stats(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    *,
    crm_id: int | None = None,
) -> list[schemas.ActivityTeamMemberOut]:
    owners = await visible_owners(db, tenant_id, user_id, permissions)

    today_start = _ist_today()
    tomorrow_start = _ist_tomorrow()
    week_start = today_start - timedelta(days=datetime.now(IST).weekday())

    base_filters = [
        Activity.tenant_id == tenant_id,
        Activity.deleted_at.is_(None),
    ]
    if owners is not None:
        base_filters.append(Activity.assigned_to.in_(owners))
    if crm_id is not None:
        base_filters.append(Activity.crm_id == crm_id)

    rows = (
        await db.execute(
            select(
                Activity.assigned_to,
                User.name,
                func.count(Activity.id).filter(Activity.completed_at.is_(None)).label("open_count"),
                func.count(Activity.id)
                .filter(Activity.completed_at.is_(None), Activity.due_at < today_start)
                .label("overdue_count"),
                func.count(Activity.id)
                .filter(
                    Activity.completed_at >= today_start, Activity.completed_at < tomorrow_start
                )
                .label("done_today"),
                func.count(Activity.id)
                .filter(Activity.completed_at >= week_start)
                .label("done_week"),
                func.count(Activity.id).label("total"),
                func.count(Activity.id)
                .filter(Activity.completed_at.is_not(None))
                .label("completed"),
                func.count(Activity.id)
                .filter(Activity.kind == "call", Activity.outcome.in_(CONNECTED_OUTCOMES))
                .label("calls_connected"),
            )
            .join(User, User.id == Activity.assigned_to)
            .where(*base_filters)
            .group_by(Activity.assigned_to, User.name)
            .order_by(User.name)
        )
    ).all()
    # New leads nobody has contacted, by owner: someone with leads to call and no activities yet
    # belongs on the list too.
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions, crm_id)
    waiting = (
        await db.execute(
            select(Lead.owner_id, User.name, func.count(Lead.id))
            .join(User, User.id == Lead.owner_id)
            .where(*scope.leads(), *not_contacted_where())
            .group_by(Lead.owner_id, User.name)
        )
    ).all()
    to_contact = {int(owner): int(n) for owner, _, n in waiting}
    have = {int(r.assigned_to) for r in rows}
    new_people = [
        schemas.ActivityTeamMemberOut(userId=str(owner), userName=name, toContact=int(n))
        for owner, name, n in waiting
        if int(owner) not in have
    ]

    members = [
        schemas.ActivityTeamMemberOut(
            userId=str(r.assigned_to),
            userName=r.name,
            open=r.open_count,
            overdue=r.overdue_count,
            doneToday=r.done_today,
            doneWeek=r.done_week,
            completionPct=round(r.completed / r.total * 100) if r.total > 0 else 0,
            callsConnected=r.calls_connected,
            toContact=to_contact.get(int(r.assigned_to), 0),
        )
        for r in rows
    ]
    return sorted([*members, *new_people], key=lambda m: m.userName.lower())


async def _can_write(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    activity: Activity,
) -> bool:
    """Check if the user can modify this activity."""
    if activity.assigned_to == user_id or activity.owner_id == user_id:
        return True
    owners = await visible_owners(db, tenant_id, user_id, permissions)
    if owners is None:
        return "leads:write" in permissions
    return activity.assigned_to in owners and "leads:write" in permissions


async def _get_activity(
    db: AsyncSession,
    tenant_id: int,
    activity_id: int,
    *,
    lock: bool = False,
    withdrawn_too: bool = False,
) -> Activity:
    stmt = select(Activity).where(
        Activity.tenant_id == tenant_id,
        Activity.id == activity_id,
        or_(Activity.deleted_at.is_(None), withdrawn())
        if withdrawn_too
        else Activity.deleted_at.is_(None),
    )
    if lock:
        stmt = stmt.with_for_update()
    a = await db.scalar(stmt)
    if a is None:
        raise ApiError("not_found", "Activity not found.", 404)
    return a


async def get_one(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], activity_id: int
) -> schemas.ActivityOut:
    """One activity this person may see (theirs, or within their reach), else 404."""
    scope = await crm_access.crm_scope(db, tenant_id, user_id, permissions)
    a = await db.scalar(select(Activity).where(*scope.activities(), Activity.id == activity_id))
    if a is None:
        raise ApiError("not_found", "Activity not found.", 404)
    return await _enrich(db, a)


async def _enrich(db: AsyncSession, a: Activity) -> schemas.ActivityOut:
    """Load names for a single activity."""
    owner = await db.get(User, a.owner_id) if a.owner_id else None
    assignee = await db.get(User, a.assigned_to) if a.assigned_to else None
    contact = (
        await db.scalar(
            select(Contact).where(Contact.id == a.contact_id, Contact.tenant_id == a.tenant_id)
        )
        if a.contact_id
        else None
    )
    lead = (
        await db.scalar(select(Lead).where(Lead.id == a.lead_id, Lead.tenant_id == a.tenant_id))
        if a.lead_id
        else None
    )
    deal = (
        await db.scalar(select(Deal).where(Deal.id == a.deal_id, Deal.tenant_id == a.tenant_id))
        if a.deal_id
        else None
    )
    out = _out(
        a,
        owner_name=owner.name if owner else None,
        contact_name=contact.name if contact else None,
        contact_phone=contact.phone_e164 if contact else None,
        lead_name=lead.requirement if lead else None,
        deal_name=deal.name if deal else None,
        assignee_name=assignee.name if assignee else None,
    )
    return (await _with_recordings(db, a.tenant_id, [out]))[0]


async def create_activity(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.ActivityIn,
    *,
    source: schemas.ActivitySource = "manual",
) -> schemas.ActivityOut:
    """Adds a to-do or logs what happened. `source` says who wrote it: "ai" when the person
    approved a change Janus Intelligence proposed (crm/ai_actions.py)."""
    contact_id: int | None = int(data.contactId) if data.contactId else None
    lead_id: int | None = int(data.leadId) if data.leadId else None
    deal_id: int | None = int(data.dealId) if data.dealId else None
    if contact_id is None and data.kind != "task":
        raise ApiError("validation_error", "Customer is required for this activity type.", 422)
    lead, deal = await _linked(db, tenant_id, user_id, permissions, lead_id, deal_id, contact_id)
    typed = await _new_text(db, tenant_id, data, lead, deal, contact_id)
    if lead is not None:
        lead.last_activity_at = now()

    assigned_to = int(data.assignedTo) if data.assignedTo else user_id
    await check_assignable(db, tenant_id, user_id, permissions, assigned_to)

    # Something that already happened (a call made, a note) is logged done, not left as a to-do.
    done = data.done or data.kind == "note"
    if not done:
        _check_reminder(data.dueAt, data.remindAt)
    ts = now()

    crm_id: int | None = int(data.crmId) if data.crmId else None
    if crm_id is None:
        crm_id = (lead.crm_id if lead else None) or (deal.crm_id if deal else None)
    else:
        # A workspace this person may not use is "not found", as on every CRM list.
        await crm_access.crm_scope(db, tenant_id, user_id, permissions, crm_id)
    follow_up_on = None
    if data.kind == "note":
        # A note belongs to the lead and its deal alike, so it shows on both (crm/notes.py).
        if lead_id is None and deal is not None:
            lead_id = deal.lead_id
        if deal_id is None and lead is not None:
            deal_id = await db.scalar(
                select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead.id)
            )
        if data.dueAt and data.outcome == "follow_up":
            follow_up_on = data.dueAt.astimezone(IST).date()

    a = Activity(
        tenant_id=tenant_id,
        kind=data.kind,
        subject=typed["subject"],
        description=typed["description"],
        lead_id=lead_id,
        deal_id=deal_id,
        contact_id=contact_id,
        owner_id=user_id,
        assigned_to=assigned_to,
        created_by=user_id,
        due_at=data.dueAt,
        all_day=data.allDay,
        priority=data.priority,
        outcome=data.outcome,
        duration_seconds=data.durationSeconds,
        remind_at=None if done else data.remindAt,
        source=source,
        crm_id=crm_id,
        location=typed["location"],
        follow_up_on=follow_up_on,
        completed_at=(min(data.dueAt, ts) if data.dueAt else ts) if done else None,
        completed_by=user_id if done else None,
    )
    db.add(a)
    await db.flush()
    record(
        db,
        "activity.created",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "activity_id": a.id,
            "kind": a.kind,
            "subject": a.subject,
            "contact_id": contact_id,
            "assigned_to": assigned_to,
            "done": done,
        },
    )
    if a.lead_id:
        await background.rescore_later(db, tenant_id, a.lead_id)
    await calendar_changed(db, tenant_id, a.id)
    out = await _enrich(db, a)
    if not done:
        await _tell_given(db, tenant_id, user_id, out)
    return out


# What an edit may change: its name in the API (and in `activity.updated`), its column, and the
# words the task history uses for it.
_FIELDS: dict[str, tuple[str, str]] = {
    "subject": ("subject", "subject"),
    "description": ("description", "details"),
    "dueAt": ("due_at", "due time"),
    "allDay": ("all_day", "all day"),
    "priority": ("priority", "priority"),
    "outcome": ("outcome", "outcome"),
    "durationSeconds": ("duration_seconds", "duration"),
    "remindAt": ("remind_at", "reminder"),
    "location": ("location", "location"),
    "contactId": ("contact_id", "customer"),
    "assignedTo": ("assigned_to", "who it is for"),
}


async def update_activity(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    activity_id: int,
    data: schemas.ActivityUpdate,
) -> schemas.ActivityOut:
    a = await _get_activity(db, tenant_id, activity_id, lock=True)
    if not await _can_write(db, tenant_id, user_id, permissions, a):
        raise ApiError("forbidden", "You cannot edit this activity.", 403)

    fields = data.model_fields_set
    hidden = field_security.current().hidden
    shown = dict(zip(("subject", "description"), field_security.task_text(a, hidden), strict=True))
    before = {name: getattr(a, column) for name, (column, _) in _FIELDS.items()}
    for key in ("subject", "description"):
        sent = getattr(data, key) if key in fields else None
        # The stored text, or the text as this person is shown it, sent back unchanged keeps the
        # stored text (the form sends both with every edit). A changed text still carrying a
        # hidden marker is refused at flush (`field_security.keep_stored_text`).
        if sent is None or sent.strip() in (
            getattr(a, key),
            field_security.scrub_text(shown[key], hidden),
        ):
            continue
        setattr(a, key, sent.strip())
        if a.owner_hidden_text and key in a.owner_hidden_text:
            # Text written now is the writer's own: its copy with the owner hidden goes.
            a.owner_hidden_text = {k: v for k, v in a.owner_hidden_text.items() if k != key} or None
    old_due = a.due_at
    if "dueAt" in fields:
        a.due_at = data.dueAt
    if "allDay" in fields and data.allDay is not None:
        a.all_day = data.allDay
    if "priority" in fields and data.priority is not None:
        a.priority = data.priority
    if "outcome" in fields:
        a.outcome = data.outcome
    if "durationSeconds" in fields:
        a.duration_seconds = data.durationSeconds
    if "remindAt" in fields:
        if data.remindAt != a.remind_at:
            a.remind_at, a.reminded_at = data.remindAt, None
    elif "dueAt" in fields:
        _follow_due(a, old_due)
    if a.completed_at is None:
        _check_reminder(a.due_at, a.remind_at)
    if "location" in fields and data.location is not None:
        a.location = data.location.strip()
    if "contactId" in fields:
        new_contact = int(data.contactId) if data.contactId else None
        if new_contact is not None and new_contact != a.contact_id:
            await _linked(db, tenant_id, user_id, permissions, None, None, new_contact)
        a.contact_id = new_contact
    handed_over = False
    if "assignedTo" in fields:
        new_assignee = int(data.assignedTo) if data.assignedTo else None
        if new_assignee is not None and new_assignee != a.assigned_to:
            await check_assignable(db, tenant_id, user_id, permissions, new_assignee)
            handed_over = a.completed_at is None
        a.assigned_to = new_assignee

    await db.flush()
    # Only what the save changed (text sent back as shown is kept at flush); nothing, no record.
    changed = [name for name, (column, _) in _FIELDS.items() if getattr(a, column) != before[name]]
    if changed:
        record(
            db,
            "activity.updated",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"activity_id": a.id, "fields": changed},
        )
        await calendar_changed(db, tenant_id, a.id)
        if a.lead_id and a.source == "follow_up":
            await _sync_lead_follow_up(db, tenant_id, a.lead_id)

    out = await _enrich(db, a)
    if handed_over:
        await _tell_given(db, tenant_id, user_id, out)
    return out


async def _tell_given(db: AsyncSession, tenant_id: int, by: int, task: schemas.ActivityOut) -> None:
    """The person an open task was planned for or handed to by someone else is told: the task,
    the customer and deal or lead, and when it is due."""
    from janus_api.crm.notifications import task_given

    due = f"due {_ist_words(task.dueAt.isoformat())}" if task.dueAt else "no due date"
    about = " · ".join(filter(None, [task.contactName, task.dealName or task.leadName, due]))
    assignee = int(task.assignedTo) if task.assignedTo else None
    await task_given(db, tenant_id, assignee, by, [(int(task.id), task.subject, about)])


async def complete_activity(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    activity_id: int,
    data: schemas.ActivityCompleteIn,
) -> schemas.ActivityOut:
    a = await _get_activity(db, tenant_id, activity_id, lock=True)
    if not await _can_write(db, tenant_id, user_id, permissions, a):
        raise ApiError("forbidden", "You cannot complete this activity.", 403)
    if a.completed_at is not None:
        raise ApiError("already_completed", "This activity is already completed.", 409)

    a.completed_at = now()
    a.completed_by = user_id
    if data.outcome is not None:
        a.outcome = data.outcome
    if data.note:
        a.outcome_note = data.note.strip()
    if data.durationSeconds is not None:
        a.duration_seconds = data.durationSeconds

    if a.lead_id:
        lead = await db.scalar(
            select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == a.lead_id)
        )
        if lead:
            lead.last_activity_at = now()

    if data.next:
        # With no subject of its own, the follow-up takes this one's, with its Owner-hidden copy.
        same = not data.next.subject
        copy = (a.owner_hidden_text or {}).get("subject") if same else None
        next_a = Activity(
            tenant_id=tenant_id,
            kind=data.next.kind,
            subject=a.subject if same else data.next.subject.strip(),
            owner_hidden_text={"subject": copy} if copy else None,
            description="",
            lead_id=a.lead_id,
            deal_id=a.deal_id,
            contact_id=a.contact_id,
            owner_id=user_id,
            assigned_to=a.assigned_to,
            created_by=user_id,
            due_at=data.next.dueAt,
            all_day=data.next.allDay,
            priority=a.priority,
            source=a.source,
            crm_id=a.crm_id,
        )
        db.add(next_a)
        await db.flush()
        a.next_activity_id = next_a.id
        record(
            db,
            "activity.created",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"activity_id": next_a.id, "kind": next_a.kind, "from_complete": a.id},
        )
        await calendar_changed(db, tenant_id, next_a.id)

    await db.flush()
    record(
        db,
        "activity.completed",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "activity_id": a.id,
            "outcome": a.outcome or "",
            "next_activity_id": a.next_activity_id,
        },
    )

    if a.lead_id:
        await _sync_lead_follow_up(db, tenant_id, a.lead_id)
        await background.rescore_later(db, tenant_id, a.lead_id)
    from janus_api.developers.outbound import emit

    await emit(db, tenant_id, "task.completed", {"activity_id": a.id})
    return await _enrich(db, a)


async def reschedule_activity(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    activity_id: int,
    data: schemas.ActivityRescheduleIn,
) -> schemas.ActivityOut:
    a = await _get_activity(db, tenant_id, activity_id, lock=True)
    if not await _can_write(db, tenant_id, user_id, permissions, a):
        raise ApiError("forbidden", "You cannot reschedule this activity.", 403)
    if a.completed_at is not None:
        raise ApiError("already_completed", "Cannot reschedule a completed activity.", 409)

    old_due = a.due_at
    a.due_at = data.dueAt
    a.all_day = data.allDay
    a.reschedule_count = (a.reschedule_count or 0) + 1
    _follow_due(a, old_due)
    await db.flush()

    record(
        db,
        "activity.rescheduled",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "activity_id": a.id,
            "from": str(old_due) if old_due else None,
            "to": str(data.dueAt),
            "count": a.reschedule_count,
        },
    )
    await calendar_changed(db, tenant_id, a.id)

    if a.lead_id and a.source == "follow_up":
        await _sync_lead_follow_up(db, tenant_id, a.lead_id)

    return await _enrich(db, a)


async def reopen_activity(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    activity_id: int,
) -> schemas.ActivityOut:
    """A done task back to open, or a withdrawn one back on its owner's list."""
    a = await _get_activity(db, tenant_id, activity_id, lock=True, withdrawn_too=True)
    if not await _can_write(db, tenant_id, user_id, permissions, a):
        raise ApiError("forbidden", "You cannot reopen this activity.", 403)
    was_withdrawn = a.deleted_at is not None
    if was_withdrawn:
        a.deleted_at, a.outcome, a.outcome_note = None, None, ""
    elif a.completed_at is None:
        raise ApiError("not_completed", "This activity is not completed.", 409)

    a.completed_at = None
    a.completed_by = None
    await db.flush()
    record(
        db,
        "activity.reopened",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"activity_id": a.id, **({"withdrawn": True} if was_withdrawn else {})},
    )
    if was_withdrawn:
        await calendar_changed(db, tenant_id, a.id)

    if a.lead_id:
        await _sync_lead_follow_up(db, tenant_id, a.lead_id)

    return await _enrich(db, a)


async def delete_activity(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    activity_id: int,
) -> None:
    a = await _get_activity(db, tenant_id, activity_id)
    if not await _can_write(db, tenant_id, user_id, permissions, a):
        raise ApiError("forbidden", "You cannot delete this activity.", 403)
    a.deleted_at = now()
    await db.flush()
    record(
        db,
        "activity.deleted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"activity_id": activity_id},
    )
    await calendar_changed(db, tenant_id, activity_id)

    if a.lead_id:
        await _sync_lead_follow_up(db, tenant_id, a.lead_id)


async def bulk_action(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.ActivityBulkIn,
) -> dict[str, Any]:
    ids = [int(i) for i in data.ids]
    activities = (
        (
            await db.execute(
                select(Activity).where(
                    Activity.tenant_id == tenant_id,
                    Activity.id.in_(ids),
                    Activity.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )

    done = 0
    completed_now: list[int] = []
    handed: list[tuple[int, str, str]] = []
    for a in activities:
        if not await _can_write(db, tenant_id, user_id, permissions, a):
            continue

        if data.action == "complete" and a.completed_at is None:
            a.completed_at = now()
            a.completed_by = user_id
            completed_now.append(a.id)
            if data.outcome:
                a.outcome = data.outcome
            done += 1
        elif data.action == "reassign" and data.assigneeId:
            # A refused assignee stops the whole batch rather than half-applying it.
            await check_assignable(db, tenant_id, user_id, permissions, int(data.assigneeId))
            if a.assigned_to != int(data.assigneeId) and a.completed_at is None:
                handed.append((a.id, a.subject, ""))
            a.assigned_to = int(data.assigneeId)
            done += 1
        elif data.action == "reschedule" and data.dueAt:
            if a.completed_at is None:
                a.due_at = data.dueAt
                a.all_day = data.allDay
                a.reschedule_count = (a.reschedule_count or 0) + 1
                done += 1
        elif data.action == "delete":
            a.deleted_at = now()
            done += 1

    await db.flush()
    record(
        db,
        f"activity.bulk_{data.action}",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"ids": ids, "done": done},
    )
    if data.action in ("reassign", "reschedule", "delete"):
        await calendar_changed(db, tenant_id, [a.id for a in activities])
    if handed and data.assigneeId:
        from janus_api.crm.notifications import task_given

        await task_given(db, tenant_id, int(data.assigneeId), user_id, handed)
    if completed_now:
        from janus_api.developers.outbound import emit

        for activity_id in completed_now:
            await emit(db, tenant_id, "task.completed", {"activity_id": activity_id})
    return {"done": done, "total": len(ids)}


# Reminders Janus or a rep's follow-up made; tasks a person wrote by hand are left to them.
SYSTEM_FOLLOW_UPS = ("follow_up", "sequence", "automation", "ai")


async def close_follow_ups(
    db: AsyncSession,
    tenant_id: int,
    *,
    lead_id: int | None,
    deal_id: int | None,
    why: str,
    by: int | None,
    sources: tuple[str, ...] = SYSTEM_FOLLOW_UPS,
    kinds: tuple[str, ...] | None = None,
) -> int:
    """A deal won or lost, or a lead lost: its open follow-up reminders are withdrawn, so they
    leave the Task Center and nobody calls a customer about a decided deal (a follow-up note
    withdraws the calls it replaces the same way). `why` is a fixed reason, never typed text: it
    is kept on the tasks and the audit row. Returns how many.
    Withdrawn tasks are not completed, so they never count as calls made. The record's history
    names them, and whoever wrote a follow-up of their own is told it was closed and why."""
    links = [Activity.lead_id == lead_id] if lead_id else []
    links += [Activity.deal_id == deal_id] if deal_id else []
    if not links:
        return 0
    ts = now()
    found = (
        await db.scalars(
            select(Activity).where(
                Activity.tenant_id == tenant_id,
                or_(*links),
                Activity.source.in_(sources),
                *([Activity.kind.in_(kinds)] if kinds else []),
                Activity.completed_at.is_(None),
                Activity.deleted_at.is_(None),
            )
        )
    ).all()
    for activity in found:
        activity.deleted_at, activity.outcome, activity.outcome_note = ts, WITHDRAWN, why
    if not found:
        return 0
    record(
        db,
        "activity.withdrawn",
        user_id=by,
        tenant_id=tenant_id,
        details={
            **({"lead_id": lead_id} if lead_id else {}),
            **({"deal_id": deal_id} if deal_id else {}),
            "ids": ",".join(str(a.id) for a in found),
            "subjects": "; ".join(a.subject for a in found)[:500],
            "why": why[:200],
        },
    )
    link = f"/deals/{deal_id}" if deal_id else f"/leads/{lead_id}"
    mine = [a for a in found if a.source == "follow_up"]
    await _tell_withdrawn(db, tenant_id, mine, why, link, by)
    if lead_id:
        await db.flush()
        await _sync_lead_follow_up(db, tenant_id, lead_id)
    return len(found)


async def _tell_withdrawn(
    db: AsyncSession,
    tenant_id: int,
    withdrawn: Sequence[Activity],
    why: str,
    link: str,
    by: int | None,
) -> None:
    """One notice to each person whose own follow-ups someone else closed, naming them."""
    from janus_api.crm.notifications import WS, tell

    by_owner: dict[int, list[Activity]] = {}
    for activity in withdrawn:
        if activity.owner_id is not None:
            by_owner.setdefault(activity.owner_id, []).append(activity)
    for owner_id, theirs in by_owner.items():
        await tell(
            db,
            tenant_id,
            owner_id,
            "tasks_withdrawn",
            f"{len(theirs)} follow-up{'s' if len(theirs) > 1 else ''} closed: {why}",
            f"{link}?{WS}",
            body="; ".join(a.subject for a in theirs),
            actor_id=by,
            record_id=theirs[0].id,
        )


async def lead_converted(
    db: AsyncSession, tenant_id: int, lead_id: int, deal_id: int, *, by: int | None
) -> None:
    """A lead became a deal. The reminders automations and the AI made to get it there are
    withdrawn (the lead was worked), and every other open task moves onto the deal, where its
    follow-ups now live, so the deal shows them and nothing stale stays on the lead."""
    await close_follow_ups(
        db,
        tenant_id,
        lead_id=lead_id,
        deal_id=None,
        why="Lead converted to a deal.",
        by=by,
        sources=("automation", "ai"),
    )
    await db.execute(
        update(Activity)
        .where(
            Activity.tenant_id == tenant_id,
            Activity.lead_id == lead_id,
            Activity.deal_id.is_(None),
            Activity.completed_at.is_(None),
            Activity.deleted_at.is_(None),
        )
        .values(deal_id=deal_id)
    )


async def _sync_lead_follow_up(db: AsyncSession, tenant_id: int, lead_id: int) -> None:
    """Reload leads.next_follow_up_on after this request's task changes. The database keeps it as
    the India date of the earliest open task, whoever writes the task (trigger
    crm_activity_follow_up, migration 0533); this only lets the rest of the request read it."""
    await db.flush()
    lead = await db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
    if lead is not None:
        await db.refresh(lead, ["next_follow_up_on"])


def _ist_words(value: object) -> str:
    """'2026-12-02 10:30:00+00:00' as '2 Dec, 4:00 PM' in India time; '' when it is not a time."""
    if not value or not isinstance(value, str) or value == "None":
        return "no date"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    local = moment.astimezone(IST) if moment.tzinfo else moment
    return local.strftime("%-d %b, %-I:%M %p")


def _history_text(action: str, details: dict[str, Any]) -> str:
    if action == "activity.created":
        return "Created"
    if action == "activity.updated":
        fields = details.get("fields") or []
        if not isinstance(fields, list):
            fields = []
        words = [_FIELDS[name][1] if name in _FIELDS else name for name in map(str, fields)]
        return f"Changed {', '.join(words)}" if words else "Edited"
    if action == "activity.rescheduled":
        return f"Moved from {_ist_words(details.get('from'))} to {_ist_words(details.get('to'))}"
    if action == "activity.completed":
        outcome = str(details.get("outcome") or "").replace("_", " ")
        return f"Marked done{f' ({outcome})' if outcome else ''}"
    if action == "activity.reopened":
        return "Reopened"
    if action == "activity.reminded":
        return "Reminder sent"
    return action.split(".", 1)[-1].replace("_", " ").capitalize()


async def history(
    db: AsyncSession, tenant_id: int, user_id: int, permissions: list[str], activity_id: int
) -> list[schemas.ActivityHistoryEntry]:
    """What happened to one activity, newest first, from the audit log."""
    from janus_api.audit.models import AuditLog

    await get_one(db, tenant_id, user_id, permissions, activity_id)
    rows = (
        await db.execute(
            select(AuditLog, User.name)
            .outerjoin(User, User.id == AuditLog.user_id)
            .where(
                AuditLog.tenant_id == tenant_id,
                AuditLog.action.like("activity.%"),
                AuditLog.action != "activity.deleted",
                AuditLog.details["activity_id"].astext == str(activity_id),
            )
            .order_by(AuditLog.id.desc())
            .limit(50)
        )
    ).all()
    return [
        schemas.ActivityHistoryEntry(
            id=str(row.id),
            action=row.action,
            userName=(name or customer_named(row.details))
            if row.action != "activity.reminded"
            else None,
            text=_history_text(row.action, dict(row.details or {})),
            createdAt=row.created_at,
        )
        for row, name in rows
    ]


async def morning_summary(
    db: AsyncSession, tenant_id: int, user_id: int
) -> schemas.MorningSummaryOut:
    from janus_api.crm.models import ActivityDigest

    row = await db.scalar(
        select(ActivityDigest).where(
            ActivityDigest.tenant_id == tenant_id, ActivityDigest.user_id == user_id
        )
    )
    return schemas.MorningSummaryOut(enabled=row.enabled if row else True)


async def set_morning_summary(
    db: AsyncSession, tenant_id: int, user_id: int, data: schemas.MorningSummaryIn
) -> schemas.MorningSummaryOut:
    from sqlalchemy.dialects.postgresql import insert

    from janus_api.crm.models import ActivityDigest

    await db.execute(
        insert(ActivityDigest)
        .values(tenant_id=tenant_id, user_id=user_id, enabled=data.enabled)
        .on_conflict_do_update(
            constraint="uq_crm_activity_digests_person",
            set_={"enabled": data.enabled, "updated_at": now()},
        )
    )
    record(
        db,
        "activity.morning_summary_set",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"enabled": data.enabled},
    )
    return schemas.MorningSummaryOut(enabled=data.enabled)
