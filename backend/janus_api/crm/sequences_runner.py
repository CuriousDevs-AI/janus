"""The worker side of sequences: carry out due steps, and stop enrolments the rules say to stop.

`run_once` claims one due enrolment (across companies, SKIP LOCKED), checks the stop rules again
at that moment, waits for the send window, and carries out the step: a WhatsApp or email row in
the chat outbox (delivered by the chat send worker) or a call or task Activity for the owner. The
step's execution row, the message or activity, and moving the enrolment on all commit together,
and the message's client key is `seq:{enrollment}:{step}`, so a step happens exactly once.

`sweep_once` runs about once a minute and stops every live enrolment a rule now applies to (a
reply, STOP, unsubscribe, bounce, deal won or lost, stage change, meeting booked), and puts back
a WhatsApp step that Meta's marketing limit refused, to try again on the next working day.
"""

import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm import sequences_send as send
from janus_api.crm import sequences_stops as stops
from janus_api.crm import sequences_time as timing
from janus_api.crm.models import Activity, Contact, Deal, Lead
from janus_api.crm.sequences import (
    LIVE,
    _settings,
    refresh_task_states,
    steps_of,
    stop,
)
from janus_api.crm.sequences_models import (
    Sequence,
    SequenceEnrollment,
    SequenceStep,
    SequenceStepExecution,
)
from janus_api.crm.template_models import MessageTemplate
from janus_api.whatsapp.models import Message

log = logging.getLogger("janus")
DONE = ("sent", "skipped", "task_open", "task_done")
SWEEP_EVERY = 60.0
RETRY_LIMIT = 3
FREQUENCY_CAP = "131049"
_next_sweep = 0.0


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Carries out one due enrolment; False when none is due."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_sequence_enrollment()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        e = await db.get(SequenceEnrollment, claim.id)
        if e is None:
            raise RuntimeError("Claimed sequence enrolment is missing")
        try:
            async with db.begin_nested():
                await advance(db, e)
        except Exception as error:
            # One broken enrolment must not be retried every second: it stops, with the reason.
            log.error(
                json.dumps(
                    {
                        "event": "sequence_step_failed",
                        "enrollment_id": e.id,
                        "exception_type": type(error).__name__,
                    }
                )
            )
            await db.refresh(e)
            e.status, e.stop_reason = "failed", "failed"
            e.pause_reason = type(error).__name__[:60]
            e.next_step_at = None
            e.stopped_at = e.updated_at = now()
        return True


def _schedule(
    e: SequenceEnrollment, steps: list[SequenceStep], settings: dict[str, Any], base: datetime
) -> None:
    e.updated_at = now()
    if e.current_step >= len(steps):
        e.status, e.completed_at, e.next_step_at = "completed", now(), None
        return
    e.next_step_at = timing.after_delay(base, steps[e.current_step].delay_minutes, settings)


def _finish(
    e: SequenceEnrollment, index: int, steps: list[SequenceStep], settings: dict[str, Any]
) -> None:
    e.current_step = index + 1
    e.last_step_at = now()
    _schedule(e, steps, settings, now())


async def advance(db: AsyncSession, e: SequenceEnrollment) -> None:
    seq = await db.get(Sequence, e.sequence_id)
    assert seq is not None
    settings = await _settings(db, seq.tenant_id, seq.settings)
    steps = await steps_of(db, seq, e.sequence_version)

    if e.wait_activity_id is not None:
        # The call or task this enrolment waited for is done (or was removed): go on from then.
        activity = await db.get(Activity, e.wait_activity_id)
        done_at = activity.completed_at if activity and activity.completed_at else now()
        await refresh_task_states(db, e.id)
        e.wait_activity_id = None
        _schedule(e, steps, settings, done_at)
        return

    reason = await stops.reason_for(db, e.id)
    if reason:
        await stop(db, e, reason)
        return
    if e.current_step >= len(steps):
        _schedule(e, steps, settings, now())
        return
    if not timing.in_window(now(), settings):
        e.next_step_at = timing.next_window(now(), settings)
        e.updated_at = now()
        return

    index = e.current_step
    step = steps[index]
    execution = await db.scalar(
        select(SequenceStepExecution)
        .where(
            SequenceStepExecution.enrollment_id == e.id, SequenceStepExecution.step_index == index
        )
        .with_for_update()
    )
    if execution is not None and execution.status in DONE:
        _finish(e, index, steps, settings)
        return
    attempt = (execution.attempts if execution else 0) + 1
    if execution is not None and execution.error_code == "frequency_cap" and attempt > RETRY_LIMIT:
        execution.status = "skipped"
        execution.error = "Meta's marketing limit for this customer was reached on every try."
        _finish(e, index, steps, settings)
        return
    if execution is None:
        execution = SequenceStepExecution(
            tenant_id=e.tenant_id, enrollment_id=e.id, step_index=index, status="failed"
        )
        db.add(execution)
    execution.step_id, execution.kind = step.id, step.kind
    execution.scheduled_for = e.next_step_at
    execution.attempts = attempt
    execution.executed_at = now()

    lead = await db.get(Lead, e.lead_id)
    contact = await db.get(Contact, e.contact_id)
    if lead is None or contact is None:
        await stop(db, e, "lead_removed", notify=False)
        return
    try:
        await _carry_out(db, e, seq, step, lead, contact, settings, execution, attempt)
    except send.StepError as error:
        execution.status = "skipped" if error.action == "skip" else "failed"
        execution.error_code, execution.error = error.code[:60], error.message[:500]
        if error.action == "skip":
            _finish(e, index, steps, settings)
        elif error.action == "retry" and attempt <= RETRY_LIMIT:
            e.next_step_at = now() + timedelta(minutes=30 * attempt)
        else:
            e.status, e.pause_reason, e.updated_at = "paused", error.code[:60], now()
            _tell_owner(e, seq, contact, f"Paused: {error.message}")
        await db.flush()
        return
    if step.kind in ("call", "task") and execution.status == "task_open" and _waits(step):
        e.current_step, e.last_step_at = index + 1, now()
        e.wait_activity_id, e.next_step_at, e.updated_at = execution.activity_id, None, now()
    else:
        _finish(e, index, steps, settings)
    await db.flush()


def _waits(step: SequenceStep) -> bool:
    return bool((step.config or {}).get("waitForCompletion", True))


def _tell_owner(e: SequenceEnrollment, seq: Sequence, contact: Contact, body: str) -> None:
    from janus_api.whatsapp import routing

    if e.owner_id:
        routing.notify(
            e.tenant_id,
            [e.owner_id],
            {
                "title": f"{seq.name} · {contact.name or contact.phone_e164 or contact.email}",
                "body": body[:200],
                "url": f"/sequences/{seq.id}?tab=people",
                "tag": f"sequence-{e.id}",
            },
        )


async def _carry_out(
    db: AsyncSession,
    e: SequenceEnrollment,
    seq: Sequence,
    step: SequenceStep,
    lead: Lead,
    contact: Contact,
    settings: dict[str, Any],
    execution: SequenceStepExecution,
    attempt: int,
) -> None:
    values = await send.context(db, e.tenant_id, lead, contact, e.owner_id)
    config = step.config or {}
    key = f"seq:{e.id}:{step.position}" + (f":{attempt}" if attempt > 1 else "")
    if step.kind in ("call", "task"):
        origin = f"From the sequence “{seq.name}”, step {step.position + 1}."

        def written(filled: dict[str, str]) -> dict[str, str]:
            subject = send.fill(str(config.get("subject") or ""), filled, []).strip()
            instructions = send.fill(str(config.get("instructions") or ""), filled, []).strip()
            return {
                "subject": (subject or f"{step.kind.title()} {contact.name}")[:500],
                "description": f"{instructions}\n\n{origin}".strip(),
            }

        shown = written(values)
        # As someone with Owner hidden reads it: written with {{owner.*}} hidden.
        owner_hidden = written(send.hide(values, frozenset({"owner"})))
        deal_id = await db.scalar(
            select(Deal.id).where(Deal.tenant_id == e.tenant_id, Deal.lead_id == e.lead_id)
        )
        # Due within the sequence's working hours, not at night or on a day off.
        due = timing.next_window(
            now() + timedelta(hours=int(config.get("dueInHours") or 4)), settings
        )
        made = await db.scalar(
            insert(Activity)
            .values(
                tenant_id=e.tenant_id,
                kind=step.kind,
                **shown,
                owner_hidden_text=owner_hidden if owner_hidden != shown else None,
                lead_id=e.lead_id,
                deal_id=deal_id,
                contact_id=e.contact_id,
                owner_id=e.owner_id,
                assigned_to=e.owner_id,
                created_by=e.owner_id,
                due_at=due,
                remind_at=now(),
                priority=str(config.get("priority") or "normal"),
                source="sequence",
                source_key=f"seq:{e.id}:{step.position}",
                crm_id=e.crm_id,
            )
            .on_conflict_do_nothing(
                index_elements=["tenant_id", "source_key"],
                index_where=text("source_key IS NOT NULL"),
            )
            .returning(Activity.id)
        )
        if made is None:
            made = await db.scalar(
                select(Activity.id).where(
                    Activity.tenant_id == e.tenant_id,
                    Activity.source_key == f"seq:{e.id}:{step.position}",
                )
            )
        execution.status, execution.activity_id = "task_open", made
        return

    chosen = settings.get("whatsappNumberId" if step.kind == "whatsapp" else "mailboxId")
    account = await send.channel_account(db, step.kind, chosen)
    if account is None:
        raise send.StepError(
            f"{step.kind}_not_connected",
            "No WhatsApp number is connected."
            if step.kind == "whatsapp"
            else "No mailbox is connected.",
        )
    template = await db.get(MessageTemplate, step.template_id) if step.template_id else None
    thread = await send.thread_for(db, account, contact, lead)
    marks = {
        "sequence_id": seq.id,
        "enrollment_id": e.id,
        "step_index": step.position,
        "workflow_name": f"Sequence: {seq.name}",
        # The template that went out, for its open and click figures (crm/email_tracking.py).
        "template_id": template.id if template is not None else None,
    }
    label = f"Sequence “{seq.name}”"
    if step.kind == "whatsapp":
        message_id = await send.send_whatsapp(
            db,
            account=account,
            thread=thread,
            contact=contact,
            template=template,
            config=config,
            values=values,
            sender_id=e.owner_id,
            client_key=key,
            marks=marks,
            label=label,
        )
    else:
        earlier_email = await db.scalar(
            select(SequenceStepExecution.id).where(
                SequenceStepExecution.enrollment_id == e.id,
                SequenceStepExecution.kind == "email",
                SequenceStepExecution.status == "sent",
                SequenceStepExecution.step_index < step.position,
            )
        )
        message_id = await send.send_email(
            db,
            account=account,
            thread=thread,
            contact=contact,
            template=template,
            config=config,
            values=values,
            sender_id=e.owner_id,
            client_key=key,
            marks=marks,
            label=label,
            first=earlier_email is None,
        )
    execution.status, execution.message_id = "sent", message_id
    execution.error_code = execution.error = None
    record(
        db,
        "crm.sequence.step_sent",
        tenant_id=e.tenant_id,
        details={"enrollment_id": e.id, "step": step.position, "message_id": message_id},
    )


# --- The periodic check --------------------------------------------------------------------


async def sweep_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """About once a minute: stop what the rules say to stop, and requeue capped WhatsApp steps."""
    global _next_sweep
    if time.monotonic() < _next_sweep:
        return False
    _next_sweep = time.monotonic() + SWEEP_EVERY
    async with factory() as db, db.begin():
        tenants = list(
            (await db.scalars(text("SELECT * FROM public.tenants_with_live_sequences()"))).all()
        )
    changed = 0
    for tenant_id in tenants:
        async with factory() as db, db.begin():
            await set_context(db, tenant_id=tenant_id)
            changed += await sweep_tenant(db, tenant_id)
    return changed > 0


async def sweep_tenant(db: AsyncSession, tenant_id: int) -> int:
    changed = 0
    for enrollment_id, reason in await stops.live_reasons(db, tenant_id):
        e = await db.scalar(
            select(SequenceEnrollment)
            .where(SequenceEnrollment.id == enrollment_id, SequenceEnrollment.status.in_(LIVE))
            .with_for_update(skip_locked=True)
        )
        if e is not None:
            await stop(db, e, reason)
            changed += 1
    capped = (
        await db.execute(
            select(SequenceStepExecution, SequenceEnrollment)
            .join(Message, Message.id == SequenceStepExecution.message_id)
            .join(SequenceEnrollment, SequenceEnrollment.id == SequenceStepExecution.enrollment_id)
            .where(
                SequenceEnrollment.tenant_id == tenant_id,
                SequenceEnrollment.status == "active",
                SequenceEnrollment.wait_activity_id.is_(None),
                SequenceStepExecution.status == "sent",
                Message.status == "failed",
                Message.error_code.contains(FREQUENCY_CAP),
            )
            .with_for_update(of=SequenceEnrollment, skip_locked=True)
        )
    ).all()
    for execution, e in capped:
        seq = await db.get(Sequence, e.sequence_id)
        assert seq is not None
        settings = await _settings(db, tenant_id, seq.settings)
        execution.status, execution.error_code = "failed", "frequency_cap"
        execution.error = "Meta's limit on marketing messages to this customer was reached."
        e.current_step = min(e.current_step, execution.step_index)
        tomorrow = (now().astimezone(timing.zone(settings)) + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        e.next_step_at, e.updated_at = timing.next_window(tomorrow, settings), now()
        changed += 1
    await db.flush()
    return changed
