"""Workflows that start on their own: from time (a quiet lead or deal, a schedule) and from a
lead's stage moving. Both run in the worker's automations lane.

Quiet ("no activity for N days"): a lead's last touch is its last activity (calls, notes, chats,
stage moves, a deal change all move it); a deal's is the later of its own last change and its
lead's last activity. Open records only, and a lead with a follow-up date still ahead is not
quiet. A record starts the workflow once per quiet stretch: the stretch's last touch is kept as
the mark, so it starts again only after something touches it and it goes quiet again.

Schedule: every day, a day of the week, or a date of the month (the 31st is the month's last day
in shorter months) at a time, in the company's time zone. Either one run with the company's
figures, or one run for each matching lead or deal (at most MAX_PER_SLOT a time). A slot missed
while the worker was down runs late if it is less than STALE_AFTER old, and never twice.

Each switched-on workflow of these kinds has a row in automation_scans with its own cursor: the
worker claims one that is due (claim_automation_scan), looks at BATCH records after the cursor
as the person the workflow runs as (so a manager's workflow only sees their team's records), and
either moves the cursor on (more to look at) or ends the pass and sets the next time to look.
Every run is started with engine.start_run, like an event's, and shows in the run history.

Lead stage changes come from a database trigger on leads (migration 0290), drained here a batch
at a time into runs of the "When a lead moves stage" workflows.
"""

import calendar
import json
import logging
import time as monotonic
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.business import engine
from janus_api.business.models import (
    AutomationScan,
    AutomationTriggerMark,
    AutomationWorkflow,
    AutomationWorkflowVersion,
)
from janus_api.business.workflow_steps import CLOSED_DEAL, OPEN_LEAD, company_zone
from janus_api.core.security import now
from janus_api.core.tenancy import set_context

log = logging.getLogger("janus")
BATCH = 200
MAX_PER_SLOT = 1000
QUIET_EVERY = timedelta(minutes=15)
STALE_AFTER = timedelta(hours=12)
RETRY_LATER = timedelta(hours=1)
# When nothing was due, the next look is this many seconds later.
IDLE_SECONDS = 30.0
_next_claim = 0.0


def clock() -> datetime:
    """Now; tests move it."""
    return now()


# --- Schedules -----------------------------------------------------------------------------------


def _at(trigger: dict[str, Any]) -> time:
    hour, minute = (int(part) for part in str(trigger.get("at") or "09:00").split(":", 1))
    return time(hour, minute)


def _runs_on(trigger: dict[str, Any], day: date) -> bool:
    frequency = str(trigger.get("frequency") or "")
    if frequency == "daily":
        return True
    if frequency == "weekly":
        return day.weekday() == int(trigger.get("weekday") or 0)
    if frequency == "monthly":
        wanted = int(trigger.get("monthDay") or 1)
        return day.day == min(wanted, calendar.monthrange(day.year, day.month)[1])
    return False


def latest_slot(trigger: dict[str, Any], zone: Any, at: datetime) -> datetime | None:
    """The last time the schedule was due, at or before `at` (UTC)."""
    local = at.astimezone(zone)
    for back in range(0, 63):
        day = local.date() - timedelta(days=back)
        if _runs_on(trigger, day):
            slot = datetime.combine(day, _at(trigger), zone)
            if slot <= local:
                return slot.astimezone(UTC)
    return None


def next_slot(trigger: dict[str, Any], zone: Any, at: datetime) -> datetime:
    """The next time the schedule is due, after `at` (UTC); a day later when it cannot say."""
    local = at.astimezone(zone)
    for ahead in range(0, 63):
        day = local.date() + timedelta(days=ahead)
        if _runs_on(trigger, day):
            slot = datetime.combine(day, _at(trigger), zone)
            if slot > local:
                return slot.astimezone(UTC)
    return at + timedelta(days=1)


def describe(trigger: dict[str, Any]) -> str:
    """ "every Monday at 9:30 AM": the schedule in words."""
    try:
        clock_words = datetime.combine(date.today(), _at(trigger)).strftime("%-I:%M %p")
    except ValueError:
        return "on a schedule"
    frequency = str(trigger.get("frequency") or "")
    if frequency == "weekly":
        return f"every {engine.WEEKDAYS[int(trigger.get('weekday') or 0) % 7]} at {clock_words}"
    if frequency == "monthly":
        day = int(trigger.get("monthDay") or 1)
        suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
        return f"on the {day}{suffix} of every month at {clock_words}"
    return f"every day at {clock_words}"


# --- Which records -------------------------------------------------------------------------------


def _filters(trigger: dict[str, Any], owner_column: Any, crm_column: Any) -> list[Any]:
    found: list[Any] = []
    workspace = str(trigger.get("workspaceId") or "")
    if workspace.isdigit():
        found.append(crm_column == int(workspace))
    owner = str(trigger.get("owner") or "")
    if owner == "unassigned":
        found.append(owner_column.is_(None))
    elif owner.isdigit():
        found.append(owner_column == int(owner))
    return found


async def _candidates(
    db: AsyncSession,
    workflow: AutomationWorkflow,
    trigger: dict[str, Any],
    who: engine.Runner,
    at: datetime,
    after: int,
) -> list[tuple[int, str]]:
    """The next batch of records (id, mark) this workflow starts for, after id `after`."""
    from janus_api.crm.crm_access import crm_scope
    from janus_api.crm.models import Deal, Lead

    kind = str(trigger.get("type"))
    tenant_id = workflow.tenant_id
    scope = await crm_scope(db, tenant_id, who.user_id, sorted(who.permissions))
    zone = await company_zone(db, tenant_id)
    today = at.astimezone(zone).date()
    stage = str(trigger.get("stage") or "")
    match = str(trigger.get("match") or "")
    if kind in ("lead_quiet", "schedule_leads"):
        lead_where: list[Any] = [
            *scope.leads(),
            Lead.id > after,
            *_filters(trigger, Lead.owner_id, Lead.crm_id),
        ]
        if kind == "lead_quiet" or match != "came_in_yesterday":
            lead_where.append(
                Lead.stage == stage if stage in OPEN_LEAD else Lead.stage.in_(OPEN_LEAD)
            )
        elif stage:
            lead_where.append(Lead.stage == stage)
        touch: Any = Lead.last_activity_at
        if kind == "lead_quiet":
            lead_where += [
                touch <= at - timedelta(days=int(trigger["days"])),
                or_(Lead.next_follow_up_on.is_(None), Lead.next_follow_up_on < today),
            ]
        elif match == "follow_up_due":
            lead_where.append(Lead.next_follow_up_on <= today)
        elif match == "came_in_yesterday":
            start = datetime.combine(today, time(0), zone)
            lead_where += [Lead.created_at >= start - timedelta(days=1), Lead.created_at < start]
        rows = (
            await db.execute(
                select(Lead.id, touch).where(*lead_where).order_by(Lead.id).limit(BATCH)
            )
        ).all()
        return [(int(row[0]), row[1].astimezone(UTC).isoformat()) for row in rows]
    owner = func.coalesce(Deal.owner_id, Lead.owner_id)
    deal_where: list[Any] = [
        *scope.deals(),
        Deal.id > after,
        Deal.stage == stage
        if stage and stage not in CLOSED_DEAL
        else Deal.stage.not_in(CLOSED_DEAL),
        *_filters(trigger, owner, Deal.crm_id),
    ]
    deal_touch: Any = func.greatest(Deal.updated_at, Lead.last_activity_at)
    if kind == "deal_quiet":
        deal_where.append(deal_touch <= at - timedelta(days=int(trigger["days"])))
    elif match == "closing_this_week":
        monday = today - timedelta(days=today.weekday())
        deal_where += [
            Deal.expected_close_at >= monday,
            Deal.expected_close_at <= monday + timedelta(days=6),
        ]
    elif match == "closing_this_month":
        last = calendar.monthrange(today.year, today.month)[1]
        deal_where += [
            Deal.expected_close_at >= today.replace(day=1),
            Deal.expected_close_at <= today.replace(day=last),
        ]
    elif match == "close_date_passed":
        deal_where.append(Deal.expected_close_at < today)
    elif match == "no_close_date":
        deal_where.append(Deal.expected_close_at.is_(None))
    rows = (
        await db.execute(
            select(Deal.id, deal_touch)
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .where(*deal_where)
            .order_by(Deal.id)
            .limit(BATCH)
        )
    ).all()
    return [(int(row[0]), row[1].astimezone(UTC).isoformat()) for row in rows]


async def _mark(
    db: AsyncSession, workflow: AutomationWorkflow, kind: str, record_id: int, mark: str
) -> bool:
    """Keep the mark; True when it is new for this record (a run should start)."""
    values = insert(AutomationTriggerMark).values(
        tenant_id=workflow.tenant_id,
        workflow_id=workflow.id,
        record_kind=kind,
        record_id=record_id,
        mark=mark,
    )
    statement = values.on_conflict_do_update(
        constraint="uq_automation_trigger_marks_record",
        set_={"mark": values.excluded.mark, "updated_at": func.now()},
        where=AutomationTriggerMark.mark != values.excluded.mark,
    ).returning(AutomationTriggerMark.id)
    return await db.scalar(statement) is not None


async def _start(
    db: AsyncSession,
    workflow: AutomationWorkflow,
    version: AutomationWorkflowVersion,
    kind: str,
    rows: list[tuple[int, str]],
    extra: dict[str, Any],
    mark: str | None = None,
) -> int:
    record_kind = "lead" if kind in ("lead_quiet", "schedule_leads") else "deal"
    started = 0
    for record_id, touch in rows:
        if await _mark(db, workflow, record_kind, record_id, mark or touch):
            event = {"trigger": kind, f"{record_kind}_id": record_id, **extra}
            if mark is None:
                event["quiet_since"] = touch
            await engine.start_run(db, workflow, version, event)
            started += 1
    return started


# --- One claimed workflow ------------------------------------------------------------------------


async def scan(db: AsyncSession, state: AutomationScan, at: datetime) -> None:
    """Look at one batch for one workflow, start its runs, and say when to look next."""
    workflow = await db.get(AutomationWorkflow, state.workflow_id)
    version = None
    if workflow is not None and workflow.live_version is not None:
        version = await db.scalar(
            select(AutomationWorkflowVersion).where(
                AutomationWorkflowVersion.workflow_id == workflow.id,
                AutomationWorkflowVersion.version == workflow.live_version,
            )
        )
    trigger = dict(version.trigger or {}) if version is not None else {}
    kind = str(trigger.get("type") or "")
    state.updated_at = at
    if workflow is None or version is None or kind not in engine.TIME_TRIGGERS:
        state.next_scan_at = at + RETRY_LATER
        return
    zone = await company_zone(db, workflow.tenant_id)
    if state.version != version.version:
        # Published again (or new): start afresh. A schedule's current slot counts as done, so
        # switching it on at 11 does not run the 9 o'clock one; the next slot runs.
        state.version, state.cursor, state.slot_at = version.version, 0, None
        state.done_slot_at = (
            latest_slot(trigger, zone, at) if kind in engine.SCHEDULE_TRIGGERS else None
        )
    if engine.trigger_problems(trigger):
        state.next_scan_at = at + RETRY_LATER
        return
    try:
        who = await engine.runner_for(
            db, workflow.tenant_id, int(version.run_as_user_id or 0), workflow.workspace_id
        )
    except engine.StepError:
        # The person it runs as left or lost access: nothing can start until it is switched on
        # again by someone who can; look again later.
        state.next_scan_at = at + RETRY_LATER
        return
    if kind in engine.QUIET_TRIGGERS:
        rows = await _candidates(db, workflow, trigger, who, at, state.cursor)
        await _start(db, workflow, version, kind, rows, {})
        full = len(rows) == BATCH
        state.cursor = rows[-1][0] if full else 0
        state.next_scan_at = at if full else at + QUIET_EVERY
        return
    slot = latest_slot(trigger, zone, at)
    if state.slot_at is None:
        if slot is None or (state.done_slot_at is not None and slot <= state.done_slot_at):
            state.next_scan_at = next_slot(trigger, zone, at)
            return
        if at - slot > STALE_AFTER:
            state.done_slot_at, state.next_scan_at = slot, next_slot(trigger, zone, at)
            return
        state.slot_at, state.cursor = slot, 0
    slot = state.slot_at
    mark = slot.astimezone(UTC).isoformat()
    extra = {"slot": mark}
    full = False
    if kind == "schedule":
        if await _mark(db, workflow, "summary", 0, mark):
            await engine.start_run(
                db, workflow, version, {"trigger": kind, "summary": True, **extra}
            )
    else:
        made = int(
            await db.scalar(
                select(func.count()).where(
                    AutomationTriggerMark.workflow_id == workflow.id,
                    AutomationTriggerMark.mark == mark,
                )
            )
            or 0
        )
        if made < MAX_PER_SLOT:
            rows = await _candidates(db, workflow, trigger, who, at, state.cursor)
            await _start(db, workflow, version, kind, rows[: MAX_PER_SLOT - made], extra, mark)
            full = len(rows) == BATCH and made + len(rows) < MAX_PER_SLOT
            if full:
                state.cursor, state.next_scan_at = rows[-1][0], at
    if not full:
        state.done_slot_at, state.slot_at, state.cursor = slot, None, 0
        state.next_scan_at = next_slot(trigger, zone, at)


async def scan_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Claim one time-based workflow that is due and scan one batch of it; False when none is
    due (then the next look is IDLE_SECONDS later, so an idle worker does not ask every second)."""
    global _next_claim
    if monotonic.monotonic() < _next_claim:
        return False
    at = clock()
    async with factory() as db, db.begin():
        claim = (
            await db.execute(
                text("SELECT * FROM public.claim_automation_scan(:as_of)"), {"as_of": at}
            )
        ).first()
        if claim is None:
            _next_claim = monotonic.monotonic() + IDLE_SECONDS
            return False
        await set_context(db, tenant_id=int(claim.tenant_id))
        state = await db.scalar(
            select(AutomationScan).where(AutomationScan.workflow_id == int(claim.workflow_id))
        )
        if state is None:
            return True
        await scan(db, state, at)
        log.info(
            json.dumps(
                {
                    "event": "workflow_scan",
                    "workflow_id": state.workflow_id,
                    "next": state.next_scan_at.isoformat(),
                }
            )
        )
    return True


# --- Lead stage changes --------------------------------------------------------------------------


async def lead_changes_once(factory: async_sessionmaker[AsyncSession], most: int = 50) -> bool:
    """Turn up to `most` lead stage changes into runs of the workflows they start."""
    async with factory() as db, db.begin():
        rows = (
            await db.execute(
                text("SELECT * FROM public.claim_automation_lead_changes(:most)"), {"most": most}
            )
        ).all()
        for row in rows:
            await set_context(db, tenant_id=int(row.tenant_id))
            await engine.enqueue_event(
                db,
                int(row.tenant_id),
                "lead_stage_changed",
                {"lead_id": int(row.lead_id)},
                change={"from": str(row.from_stage), "to": str(row.to_stage)},
                depth=int(row.depth or 0),
            )
    return bool(rows)
