"""CRM activity tracking: calls, meetings, emails, tasks and notes on leads, deals and contacts.

Unified task center — every follow-up, call, meeting and task goes here.  Lead
follow-ups are activities with source='follow_up'; the legacy
leads.next_follow_up_on is derived from the earliest open activity.
"""

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import and_, case, func, literal_column, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import crm_access, schemas
from janus_api.crm.models import Activity, Contact, Deal, Lead
from janus_api.crm.service import visible_owners

IST = timezone(timedelta(hours=5, minutes=30))


def _ist_today() -> datetime:
    """Start of today in IST, as a UTC datetime."""
    n = datetime.now(IST)
    return datetime(n.year, n.month, n.day, tzinfo=IST).astimezone(timezone.utc)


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


def ist_day_start(day: date) -> datetime:
    """Midnight at the start of an India day, as a UTC datetime."""
    return datetime(day.year, day.month, day.day, tzinfo=IST).astimezone(timezone.utc)


def _ist_tomorrow() -> datetime:
    return _ist_today() + timedelta(days=1)


def _ist_week_end() -> datetime:
    """End of IST week (next Monday 00:00 IST)."""
    today_ist = _ist_today()
    n = datetime.now(IST)
    days_until_monday = (7 - n.weekday()) % 7
    if days_until_monday == 0:
        days_until_monday = 7
    return today_ist + timedelta(days=days_until_monday)


def _out(
    a: Activity,
    owner_name: str | None = None,
    contact_name: str | None = None,
    contact_phone: str | None = None,
    lead_name: str | None = None,
    deal_name: str | None = None,
    assignee_name: str | None = None,
) -> schemas.ActivityOut:
    return schemas.ActivityOut(
        id=str(a.id),
        kind=a.kind,
        subject=a.subject,
        description=a.description,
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


def _base_query():
    """Shared base SELECT with joins for names."""
    owner = aliased(User, flat=True)
    assignee = aliased(User, flat=True)
    c = aliased(Contact, flat=True)
    l = aliased(Lead, flat=True)
    d = aliased(Deal, flat=True)
    return (
        select(
            Activity,
            owner.name.label("owner_name"),
            c.name.label("contact_name"),
            c.phone_e164.label("contact_phone"),
            l.requirement.label("lead_name"),
            d.name.label("deal_name"),
            assignee.name.label("assignee_name"),
        )
        .outerjoin(owner, owner.id == Activity.owner_id)
        .outerjoin(assignee, assignee.id == Activity.assigned_to)
        .outerjoin(c, and_(c.id == Activity.contact_id, c.tenant_id == Activity.tenant_id))
        .outerjoin(l, and_(l.id == Activity.lead_id, l.tenant_id == Activity.tenant_id))
        .outerjoin(d, and_(d.id == Activity.deal_id, d.tenant_id == Activity.tenant_id))
    ), owner, assignee, c, l, d


def _apply_scope(query, tenant_id: int, owners: list[int] | None):
    """Filter by tenant and optionally by visible owner set."""
    query = query.where(Activity.tenant_id == tenant_id)
    query = query.where(Activity.deleted_at.is_(None))
    if owners is not None:
        query = query.where(Activity.assigned_to.in_(owners))
    return query


def _apply_bucket(query, bucket: str | None):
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
    return query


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
    if scope == "mine":
        owners = [user_id]
    elif scope == "team":
        owners = await visible_owners(db, tenant_id, user_id, permissions)
        if owners is None:
            owners = None  # read_all → see all
        # team must be at least own + team
    else:
        owners = await visible_owners(db, tenant_id, user_id, permissions)

    q_base, *_ = _base_query()
    q_base = _apply_scope(q_base, tenant_id, owners)
    # Only workspaces this person may see; a workspace they may not see is a 404.
    workspaces = await crm_access.crm_scope(db, tenant_id, user_id, permissions, crm_id)
    q_base = q_base.where(*workspaces.workspace(Activity.crm_id))
    q_base = _apply_bucket(q_base, bucket)

    if assignee_id is not None:
        q_base = q_base.where(Activity.assigned_to == assignee_id)
    if contact_id is not None:
        q_base = q_base.where(Activity.contact_id == contact_id)
    if lead_id is not None:
        q_base = q_base.where(Activity.lead_id == lead_id)
    if deal_id is not None:
        q_base = q_base.where(Activity.deal_id == deal_id)
    if kind is not None:
        q_base = q_base.where(Activity.kind == kind)
    if crm_id is not None:
        q_base = q_base.where(Activity.crm_id == crm_id)
    # Calendar range: activities due on these India days, both included.
    if from_date is not None:
        q_base = q_base.where(Activity.due_at >= from_date)
    if to_date is not None:
        q_base = q_base.where(Activity.due_at < to_date)
    if q:
        pattern = f"%{q}%"
        q_base = q_base.where(Activity.subject.ilike(pattern))

    # Keyset pagination on (due_at NULLS LAST, id); "done" pages on (completed_at DESC, id DESC).
    # The cursor is "<iso timestamp or null>,<id>" taken from the last row of the previous page.
    c_ts, c_id = _parse_cursor(cursor) if cursor else (None, None)
    if bucket == "done":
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
    return [
        _out(a, oname, cname, cphone, lname, dname, aname)
        for a, oname, cname, cphone, lname, dname, aname in rows
    ]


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
        raise ApiError("invalid_cursor", "This page link is not valid. Reload the list.", 422) from error
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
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
    if scope == "mine":
        owners = [user_id]
    else:
        owners = await visible_owners(db, tenant_id, user_id, permissions)

    today_start = _ist_today()
    tomorrow_start = _ist_tomorrow()
    week_end = _ist_week_end()

    base = select(Activity).where(
        Activity.tenant_id == tenant_id, Activity.deleted_at.is_(None)
    )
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
                .filter(Activity.completed_at >= today_start, Activity.completed_at < tomorrow_start)
                .label("done_today"),
                func.count(Activity.id)
                .filter(Activity.completed_at >= week_start)
                .label("done_week"),
                func.count(Activity.id).label("total"),
                func.count(Activity.id)
                .filter(Activity.completed_at.is_not(None))
                .label("completed"),
                func.count(Activity.id)
                .filter(Activity.kind == "call", Activity.outcome == "connected")
                .label("calls_connected"),
            )
            .join(User, User.id == Activity.assigned_to)
            .where(*base_filters)
            .group_by(Activity.assigned_to, User.name)
            .order_by(User.name)
        )
    ).all()

    return [
        schemas.ActivityTeamMemberOut(
            userId=str(r.assigned_to),
            userName=r.name,
            open=r.open_count,
            overdue=r.overdue_count,
            doneToday=r.done_today,
            doneWeek=r.done_week,
            completionPct=round(r.completed / r.total * 100) if r.total > 0 else 0,
            callsConnected=r.calls_connected,
        )
        for r in rows
    ]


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
    db: AsyncSession, tenant_id: int, activity_id: int, *, lock: bool = False
) -> Activity:
    stmt = select(Activity).where(
        Activity.tenant_id == tenant_id,
        Activity.id == activity_id,
        Activity.deleted_at.is_(None),
    )
    if lock:
        stmt = stmt.with_for_update()
    a = await db.scalar(stmt)
    if a is None:
        raise ApiError("not_found", "Activity not found.", 404)
    return a


async def _enrich(db: AsyncSession, a: Activity) -> schemas.ActivityOut:
    """Load names for a single activity."""
    owner = await db.get(User, a.owner_id) if a.owner_id else None
    assignee = await db.get(User, a.assigned_to) if a.assigned_to else None
    contact = await db.scalar(
        select(Contact).where(Contact.id == a.contact_id, Contact.tenant_id == a.tenant_id)
    ) if a.contact_id else None
    lead = await db.scalar(
        select(Lead).where(Lead.id == a.lead_id, Lead.tenant_id == a.tenant_id)
    ) if a.lead_id else None
    deal = await db.scalar(
        select(Deal).where(Deal.id == a.deal_id, Deal.tenant_id == a.tenant_id)
    ) if a.deal_id else None
    return _out(
        a,
        owner_name=owner.name if owner else None,
        contact_name=contact.name if contact else None,
        contact_phone=contact.phone_e164 if contact else None,
        lead_name=lead.requirement if lead else None,
        deal_name=deal.name if deal else None,
        assignee_name=assignee.name if assignee else None,
    )


async def create_activity(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.ActivityIn,
) -> schemas.ActivityOut:
    contact_id: int | None = int(data.contactId) if data.contactId else None
    if contact_id is not None:
        contact = await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
        )
        if contact is None:
            raise ApiError("not_found", "Customer not found.", 404)
    elif data.kind != "task":
        raise ApiError("validation_error", "Customer is required for this activity type.", 422)

    lead_id: int | None = int(data.leadId) if data.leadId else None
    if lead_id is not None:
        lead = await db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
        if lead is None:
            raise ApiError("not_found", "Lead not found.", 404)
        lead.last_activity_at = now()

    deal_id: int | None = int(data.dealId) if data.dealId else None
    if deal_id is not None:
        deal = await db.scalar(select(Deal).where(Deal.tenant_id == tenant_id, Deal.id == deal_id))
        if deal is None:
            raise ApiError("not_found", "Deal not found.", 404)

    assigned_to = int(data.assignedTo) if data.assignedTo else user_id
    await check_assignable(db, tenant_id, user_id, permissions, assigned_to)

    crm_id: int | None = int(data.crmId) if data.crmId else None
    if crm_id is None and lead_id is not None:
        lead_obj = await db.scalar(select(Lead).where(Lead.id == lead_id, Lead.tenant_id == tenant_id))
        if lead_obj and lead_obj.crm_id:
            crm_id = lead_obj.crm_id

    a = Activity(
        tenant_id=tenant_id,
        kind=data.kind,
        subject=data.subject.strip(),
        description=data.description.strip(),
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
        remind_at=data.remindAt,
        source="manual",
        crm_id=crm_id,
        location=data.location.strip(),
    )
    db.add(a)
    await db.flush()
    record(
        db,
        "activity.created",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "activity_id": a.id, "kind": a.kind,
            "subject": a.subject, "contact_id": contact_id,
            "assigned_to": assigned_to,
        },
    )
    return await _enrich(db, a)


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
    if "subject" in fields and data.subject is not None:
        a.subject = data.subject.strip()
    if "description" in fields and data.description is not None:
        a.description = data.description.strip()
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
        a.remind_at = data.remindAt
    if "location" in fields and data.location is not None:
        a.location = data.location.strip()
    if "contactId" in fields:
        a.contact_id = int(data.contactId) if data.contactId else None
    if "assignedTo" in fields:
        new_assignee = int(data.assignedTo) if data.assignedTo else None
        if new_assignee is not None and new_assignee != a.assigned_to:
            await check_assignable(db, tenant_id, user_id, permissions, new_assignee)
        a.assigned_to = new_assignee

    await db.flush()
    record(
        db, "activity.updated", user_id=user_id, tenant_id=tenant_id,
        details={"activity_id": a.id, "fields": list(fields)},
    )

    if a.lead_id and a.source == "follow_up":
        await _sync_lead_follow_up(db, tenant_id, a.lead_id)

    return await _enrich(db, a)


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

    next_out: schemas.ActivityOut | None = None
    if data.next:
        next_a = Activity(
            tenant_id=tenant_id,
            kind=data.next.kind,
            subject=data.next.subject.strip() if data.next.subject else a.subject,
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
            db, "activity.created", user_id=user_id, tenant_id=tenant_id,
            details={"activity_id": next_a.id, "kind": next_a.kind, "from_complete": a.id},
        )

    await db.flush()
    record(
        db, "activity.completed", user_id=user_id, tenant_id=tenant_id,
        details={
            "activity_id": a.id, "outcome": a.outcome or "",
            "next_activity_id": a.next_activity_id,
        },
    )

    if a.lead_id:
        await _sync_lead_follow_up(db, tenant_id, a.lead_id)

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
    await db.flush()

    record(
        db, "activity.rescheduled", user_id=user_id, tenant_id=tenant_id,
        details={
            "activity_id": a.id,
            "from": str(old_due) if old_due else None,
            "to": str(data.dueAt),
            "count": a.reschedule_count,
        },
    )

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
    a = await _get_activity(db, tenant_id, activity_id, lock=True)
    if not await _can_write(db, tenant_id, user_id, permissions, a):
        raise ApiError("forbidden", "You cannot reopen this activity.", 403)
    if a.completed_at is None:
        raise ApiError("not_completed", "This activity is not completed.", 409)

    a.completed_at = None
    a.completed_by = None
    await db.flush()
    record(
        db, "activity.reopened", user_id=user_id, tenant_id=tenant_id,
        details={"activity_id": a.id},
    )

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
        db, "activity.deleted", user_id=user_id, tenant_id=tenant_id,
        details={"activity_id": activity_id},
    )

    if a.lead_id:
        await _sync_lead_follow_up(db, tenant_id, a.lead_id)


async def bulk_action(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    permissions: list[str],
    data: schemas.ActivityBulkIn,
) -> dict:
    ids = [int(i) for i in data.ids]
    activities = (
        await db.execute(
            select(Activity).where(
                Activity.tenant_id == tenant_id,
                Activity.id.in_(ids),
                Activity.deleted_at.is_(None),
            )
        )
    ).scalars().all()

    done = 0
    for a in activities:
        if not await _can_write(db, tenant_id, user_id, permissions, a):
            continue

        if data.action == "complete" and a.completed_at is None:
            a.completed_at = now()
            a.completed_by = user_id
            if data.outcome:
                a.outcome = data.outcome
            done += 1
        elif data.action == "reassign" and data.assigneeId:
            # A refused assignee stops the whole batch rather than half-applying it.
            await check_assignable(db, tenant_id, user_id, permissions, int(data.assigneeId))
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
        db, f"activity.bulk_{data.action}", user_id=user_id, tenant_id=tenant_id,
        details={"ids": ids, "done": done},
    )
    return {"done": done, "total": len(ids)}


async def _sync_lead_follow_up(db: AsyncSession, tenant_id: int, lead_id: int) -> None:
    """Keep leads.next_follow_up_on in sync with the earliest open activity date."""
    lead = await db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
    if lead is None:
        return
    earliest = await db.scalar(
        select(func.min(Activity.due_at)).where(
            Activity.tenant_id == tenant_id,
            Activity.lead_id == lead_id,
            Activity.completed_at.is_(None),
            Activity.deleted_at.is_(None),
            Activity.due_at.is_not(None),
        )
    )
    # The India day it falls on: an all-day task at 10:00 IST is 04:30 UTC, still the same day,
    # but anything before 05:30 IST would otherwise land on the previous date.
    lead.next_follow_up_on = earliest.astimezone(IST).date() if earliest else None
