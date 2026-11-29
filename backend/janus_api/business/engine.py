"""The workflow runner: carries out a workflow's steps, one run at a time, in the worker.

A run is an `AutomationExecution`. It waits as `pending_approval` until someone approves it, or as
`queued` when the workflow needs no approval. The worker claims one approved or queued run, then
carries out its steps in order, inside one transaction, and records each step's outcome on the run.

Only the steps in `SUPPORTED` are carried out. A run whose workflow has any other step is refused
before anything happens, so a workflow never half-runs because a later step was only a plan.

Steps act as a person, never as Janus itself: the person who approved the run, or else the person
who started it (for a run started by an event, the person who made the workflow). Their current
role decides what the step may do, exactly as it would if they did it on the screen.
"""

import json
import logging
import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.business.models import AutomationExecution, AutomationWorkflow
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.portfolio.periods import inr

APPROVAL_ACTIONS = frozenset({"approval", "request_approval", "require_approval"})
# What Janus carries out, by step action, with the modules each is offered under.
SUPPORTED: dict[str, frozenset[str]] = {
    "approval": frozenset({"business", "logic", ""}),
    "send_notification": frozenset({"communication", "team_chat", ""}),
    "create_task": frozenset({"projects_delivery"}),
    "update_lead_stage": frozenset({"crm_sales"}),
    "assign_owner": frozenset({"crm_sales"}),
    "create_activity": frozenset({"crm_sales"}),
    "add_tag": frozenset({"crm_sales"}),
    "create_deal": frozenset({"crm_sales"}),
    # Customer chats (WhatsApp and email): the steps of an auto-reply or a hand-off.
    "send_chat_message": frozenset({"crm_sales"}),
    "assign_chat": frozenset({"crm_sales"}),
    "add_chat_note": frozenset({"crm_sales"}),
    "tag_chat": frozenset({"crm_sales"}),
    "close_chat": frozenset({"crm_sales"}),
    "summarize_chat": frozenset({"crm_sales"}),
}
CHAT_ACTIONS = frozenset(
    {
        "send_chat_message",
        "assign_chat",
        "add_chat_note",
        "tag_chat",
        "close_chat",
        "summarize_chat",
    }
)
# Why a step Janus does not carry out is refused, when there is more to say than "not yet".
UNSUPPORTED_REASONS = {
    ("create_task", "crm_sales"): (
        "CRM follow-up tasks are kept on the CRM screen, so a workflow cannot create them yet. "
        "Use a Projects & Delivery task or a Team Chat message instead."
    ),
}
CHAT_TRIGGERS = ("chat_started", "chat_message", "chat_overdue", "chat_closed", "chat_opted_out")
EVENT_TRIGGERS = (
    "lead_created",
    "ticket_created",
    "spend_requested",
    "credit_note_raised",
    "deal_won",
    "deal_lost",
    "deal_stage_changed",
    "deal_reopened",
    *CHAT_TRIGGERS,
)
# The fields of the record a run is about, by record: {"lead": {"name": ...}}.
Values = dict[str, dict[str, Any]]
TOKEN = re.compile(r"\{\{\s*([a-z_]+)\.([a-z_]+)\s*\}\}")


class StepError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def step_action(step: object) -> tuple[str, str]:
    """A saved step's action and module: the editor saves `action`, templates save `type`."""
    raw = step if isinstance(step, dict) else {}
    action = raw.get("action") or raw.get("type") or ""
    action = "approval" if action in APPROVAL_ACTIONS else str(action)
    return action, str(raw.get("module") or "")


def is_supported(action: str, module: str) -> bool:
    return module in SUPPORTED.get(action, frozenset())


def refusals(actions: list[Any]) -> list[dict[str, Any]]:
    """Every enabled step Janus would not carry out, with the reason shown to the person."""
    refused = []
    for index, step in enumerate(actions):
        if isinstance(step, dict) and step.get("disabled") is True:
            continue
        action, module = step_action(step)
        if not is_supported(action, module):
            refused.append(
                {
                    "index": index,
                    "id": str(step.get("id", index)) if isinstance(step, dict) else str(index),
                    "action": action,
                    "module": module,
                    "reason": UNSUPPORTED_REASONS.get(
                        (action, module),
                        f"Janus does not carry out “{action.replace('_', ' ') or 'unnamed'}” "
                        "steps yet. Remove or disable this step to run the workflow.",
                    ),
                }
            )
    return refused


# What a step must be told before it can run, by action: (config field, what to ask for).
REQUIRED: dict[str, tuple[tuple[str, str], ...]] = {
    "send_notification": (
        ("channel", "choose the Team Chat channel to post in"),
        ("message", "write the message to post"),
    ),
    "create_task": (
        ("project", "choose the project to add the task to"),
        ("title", "name the task"),
    ),
    "update_lead_stage": (("stage", "choose the stage to move the lead to"),),
    "assign_owner": (("ownerId", "choose the team member to assign"),),
    "create_activity": (
        ("activityType", "choose the activity type"),
        ("subject", "describe the activity"),
    ),
    "add_tag": (("tagName", "enter the tag name"),),
    "create_deal": (),
    "send_chat_message": (),  # a message or a template: checked in problems()
    "assign_chat": (("assignTo", "choose who gets the chat"),),
    "add_chat_note": (("note", "write the note"),),
    "tag_chat": (("tagName", "enter the tag name"),),
    "close_chat": (("reason", "choose why the chat is closed"),),
    "summarize_chat": (),
}
# The record a workflow's trigger gives its steps, for {{lead.name}} and the like.
TRIGGER_RECORD = {
    "lead_created": "lead",
    "ticket_created": "ticket",
    "spend_requested": "spend",
    "credit_note_raised": "credit_note",
    **{trigger: "chat" for trigger in CHAT_TRIGGERS},
}
# A chat's run also knows the chat's lead, so lead steps and {{lead.name}} work there too.
ALSO_GIVES = {trigger: {"lead"} for trigger in CHAT_TRIGGERS}
# Each record in words, for a step that uses a field its trigger does not give.
RECORD_WORDS = {
    "lead": "lead",
    "ticket": "ticket",
    "spend": "spend request",
    "credit_note": "credit note or write-off",
    "chat": "customer chat",
}


def problems(trigger: dict[str, Any] | None, actions: list[Any]) -> list[str]:
    """Why a workflow would not run as it stands, in words for the person: a step Janus does not
    carry out, a step not filled in, or a field its trigger does not give. Empty when ready."""
    found = [f"Step {item['index'] + 1}: {item['reason']}" for item in refusals(actions)]
    enabled = [
        (index, step)
        for index, step in enumerate(actions)
        if not (isinstance(step, dict) and step.get("disabled") is True)
    ]
    if not enabled:
        return ["Add a step: this workflow does nothing yet."]
    trigger_type = str((trigger or {}).get("type") or "")
    record = TRIGGER_RECORD.get(trigger_type)
    given = {record, *ALSO_GIVES.get(trigger_type, set())}
    for index, step in enabled:
        action, module = step_action(step)
        if not is_supported(action, module) or not isinstance(step, dict):
            continue
        raw = step.get("config")
        config: dict[str, Any] = raw if isinstance(raw, dict) else {}
        for field, ask in REQUIRED.get(action, ()):
            if not str(config.get(field) or "").strip():
                found.append(f"Step {index + 1}: {ask}.")
        if action in CHAT_ACTIONS and record != "chat":
            found.append(f"Step {index + 1}: chat steps need a workflow that starts from a chat.")
        if action == "send_chat_message" and not (
            str(config.get("message") or "").strip() or str(config.get("templateName") or "")
        ):
            found.append(f"Step {index + 1}: write the message or choose a template.")
        fields = [f for f, _ in REQUIRED.get(action, ())]
        if action == "send_chat_message":
            fields += ["message", "subject"]
        for field in fields:
            for match in TOKEN.finditer(str(config.get(field) or "")):
                if match.group(1) not in given:
                    found.append(
                        f"Step {index + 1} uses {match.group(0)}, but this workflow does not start"
                        f" from a {RECORD_WORDS.get(match.group(1), match.group(1))}."
                    )
    return found


def refused_result(actions: list[Any]) -> dict[str, Any]:
    refused = refusals(actions)
    return {
        "steps": [
            {
                "index": item["index"],
                "id": item["id"],
                "action": item["action"],
                "module": item["module"],
                "status": "refused",
                "error": {"code": "unsupported_step", "message": item["reason"]},
            }
            for item in refused
        ],
        "error": {
            "code": "unsupported_steps",
            "message": "Nothing was run: this workflow has steps Janus does not carry out yet.",
        },
    }


def initial_status(workflow: AutomationWorkflow) -> str:
    if refusals(workflow.actions or []):
        return "refused"
    return "pending_approval" if workflow.requires_approval else "queued"


def _in_hours(moment: Any, start: str, end: str, every_day: bool = False) -> bool:
    """Whether an instant falls in working hours, India time: Monday to Saturday, or every
    day when the business opens on Sundays too."""
    from datetime import timezone

    local = moment.astimezone(timezone(timedelta(hours=5, minutes=30)))
    clock = local.strftime("%H:%M")
    return bool((every_day or local.weekday() < 6) and start <= clock < end)


def matches(trigger: dict[str, Any], facts: dict[str, Any]) -> bool:
    """The trigger's own filters, for events that carry facts (chats): a keyword in the
    message, one number or inbox, only outside working hours, one closing reason."""
    keyword = str(trigger.get("keyword") or "").strip().casefold()
    if keyword and not re.search(
        rf"(?<!\w){re.escape(keyword)}(?!\w)", str(facts.get("text") or "").casefold()
    ):
        return False
    number = str(trigger.get("numberId") or "")
    if number and number != str(facts.get("number_id") or ""):
        return False
    reason = str(trigger.get("reason") or "")
    if reason and reason != str(facts.get("reason") or ""):
        return False
    if trigger.get("hours") == "outside" and facts.get("at") is not None:
        start = str(trigger.get("from") or "09:30")
        end = str(trigger.get("to") or "18:30")
        if _in_hours(facts["at"], start, end, trigger.get("days") == "all"):
            return False
    return True


async def enqueue_event(
    db: AsyncSession,
    tenant_id: int,
    event: str,
    record_ref: dict[str, int],
    facts: dict[str, Any] | None = None,
) -> None:
    """Start a run of every switched-on workflow this event triggers. Runs wait for the worker.
    Facts (a chat's message, number, time) let a trigger filter which events start it."""
    workflows = (
        await db.scalars(
            select(AutomationWorkflow).where(
                AutomationWorkflow.tenant_id == tenant_id,
                AutomationWorkflow.status == "active",
                AutomationWorkflow.trigger["type"].astext == event,
            )
        )
    ).all()
    if facts is not None:
        workflows = [w for w in workflows if matches(dict(w.trigger or {}), facts)]
    for workflow in workflows:
        status = initial_status(workflow)
        db.add(
            AutomationExecution(
                tenant_id=tenant_id,
                workflow_id=workflow.id,
                status=status,
                event={"trigger": event, **record_ref, "requested_by": workflow.created_by},
                result=refused_result(workflow.actions or []) if status == "refused" else {},
                completed_at=now() if status == "refused" else None,
            )
        )
    if workflows:
        await db.flush()


# Where a lead came from, as a message says it: "came in from WhatsApp", "from a team member".
SOURCE_WORDS = {
    "website": "your website",
    "whatsapp": "WhatsApp",
    "phone_call": "a phone call",
    "webhook": "a connected app",
    "api": "a connected app",
    "csv_import": "an import",
    "meta_lead_ads": "Meta ads",
    "indiamart": "IndiaMART",
    "manual": "a team member",
    "referral": "a referral",
}


async def _context(db: AsyncSession, run: AutomationExecution) -> Values:
    """The record a run is about, as the fields a step's text may use: {{lead.name}}."""
    from janus_api.crm.models import Contact, Lead
    from janus_api.support.models import SupportTicket

    values: Values = {}
    lead_id = run.event.get("lead_id")
    if isinstance(lead_id, int):
        row = (
            await db.execute(
                select(Lead, Contact)
                .join(Contact, Contact.id == Lead.contact_id)
                .where(Lead.tenant_id == run.tenant_id, Lead.id == lead_id)
            )
        ).first()
        if row is None:
            raise StepError("record_missing", "The lead this run is about no longer exists.")
        lead, contact = row
        values["lead"] = {
            "id": lead.id,
            "name": contact.name or "New lead",
            "company": contact.company,
            "requirement": lead.requirement,
            "source": SOURCE_WORDS.get(lead.source, lead.source.replace("_", " ")),
            "stage": lead.stage,
        }
    ticket_id = run.event.get("ticket_id")
    if isinstance(ticket_id, int):
        ticket = await db.scalar(
            select(SupportTicket).where(
                SupportTicket.tenant_id == run.tenant_id, SupportTicket.id == ticket_id
            )
        )
        if ticket is None:
            raise StepError("record_missing", "The ticket this run is about no longer exists.")
        values["ticket"] = {
            "id": ticket.id,
            "number": ticket.number,
            "subject": ticket.subject,
            "priority": ticket.priority,
            "status": ticket.status,
        }
    request_id = run.event.get("fund_request_id")
    if isinstance(request_id, int):
        from janus_api.finance.models import FinanceFundRequest

        spend = await db.scalar(
            select(FinanceFundRequest).where(
                FinanceFundRequest.tenant_id == run.tenant_id, FinanceFundRequest.id == request_id
            )
        )
        if spend is None:
            raise StepError("record_missing", "The spend request this run is about is gone.")
        values["spend"] = {
            "id": spend.id,
            "number": spend.number,
            "purpose": spend.purpose,
            "amount": inr(Decimal(spend.amount_paise) / 100),
            "requested_by": spend.requested_by_name,
            "budget_line": spend.budget_line_key,
        }
    chat_id = run.event.get("conversation_id")
    if isinstance(chat_id, int):
        from janus_api.whatsapp.automation import chat_values

        found_chat = await chat_values(db, run.tenant_id, chat_id)
        if found_chat is None:
            raise StepError("record_missing", "The chat this run is about no longer exists.")
        values["chat"] = found_chat
    note_id = run.event.get("credit_note_id")
    if isinstance(note_id, int):
        from janus_api.finance.models import FinanceCreditNote, FinanceInvoice

        found = (
            await db.execute(
                select(FinanceCreditNote, FinanceInvoice)
                .join(FinanceInvoice, FinanceInvoice.id == FinanceCreditNote.invoice_id)
                .where(
                    FinanceCreditNote.tenant_id == run.tenant_id, FinanceCreditNote.id == note_id
                )
            )
        ).first()
        if found is None:
            raise StepError("record_missing", "The credit note this run is about is gone.")
        note, invoice = found
        values["credit_note"] = {
            "id": note.id,
            "number": note.number,
            "kind": {"credit": "Credit note", "write-off": "Write-off"}.get(note.kind, note.kind),
            "amount": inr(Decimal(note.amount_paise) / 100),
            "reason": note.reason,
            "invoice": invoice.number,
            "customer": invoice.customer_company or invoice.customer,
        }
    return values


def _fill(template: object, values: Values, field: str) -> str:
    if not isinstance(template, str) or not template.strip():
        raise StepError("missing_config", f"Set “{field}” in this step's configuration.")

    def replace(match: re.Match[str]) -> str:
        group, name = match.group(1), match.group(2)
        if group not in values or name not in values[group]:
            raise StepError(
                "unknown_field", f"“{match.group(0)}” is not available to this run's record."
            )
        return str(values[group][name])

    return TOKEN.sub(replace, template).strip()


class Runner:
    """The person a run acts as, with their current role's permissions."""

    def __init__(self, user_id: int, permissions: set[str]) -> None:
        self.user_id, self.permissions = user_id, permissions


async def _runner(
    db: AsyncSession, run: AutomationExecution, workflow: AutomationWorkflow
) -> Runner:
    from janus_api.business.service import ensure_workspace_access
    from janus_api.org.service import membership, permissions_of

    user_id = run.approved_by or run.event.get("requested_by") or workflow.created_by
    try:
        member, role = await membership(db, int(user_id), run.tenant_id)
        await ensure_workspace_access(db, run.tenant_id, int(user_id), workflow.workspace_id)
    except ApiError as error:
        raise StepError(
            "runner_not_allowed",
            "The person this run acts for is no longer an active member with access to it.",
        ) from error
    return Runner(int(user_id), set(permissions_of(member, role)))


async def _send_notification(
    db: AsyncSession,
    run: AutomationExecution,
    index: int,
    config: dict[str, Any],
    values: Values,
    who: Runner,
) -> dict[str, Any]:
    """Post in a Team Chat channel the person has joined, as that person."""
    from janus_api.team.models import TeamMessage, TeamSpace
    from janus_api.team.service import ANNOUNCER, _member

    name = str(config.get("channel") or "").strip().lstrip("#").lower()
    if not name:
        raise StepError("missing_config", "Set “channel” to the Team Chat channel to post in.")
    body = _fill(config.get("message"), values, "message")
    if len(body) > 4000:
        raise StepError("message_too_long", "The message is longer than 4,000 characters.")
    space = await db.scalar(
        select(TeamSpace).where(
            TeamSpace.tenant_id == run.tenant_id,
            TeamSpace.kind == "channel",
            TeamSpace.name == name,
        )
    )
    if space is None:
        raise StepError("channel_not_found", f"There is no Team Chat channel called #{name}.")
    if space.announcements and ANNOUNCER not in who.permissions:
        raise StepError(
            "announcers_only", "Only people who make announcements can post in this channel."
        )
    if await _member(db, space.id, who.user_id) is None:
        raise StepError("not_joined", f"The person this run acts for has not joined #{name}.")
    key = f"workflow-run-{run.id}-{index}"
    message = await db.scalar(
        select(TeamMessage).where(
            TeamMessage.tenant_id == run.tenant_id,
            TeamMessage.author_id == who.user_id,
            TeamMessage.idempotency_key == key,
        )
    )
    if message is None:
        message = TeamMessage(
            tenant_id=run.tenant_id,
            space_id=space.id,
            author_id=who.user_id,
            body=body,
            kind="announcement" if space.announcements else "text",
            idempotency_key=key,
        )
        db.add(message)
        await db.flush()
    return {"detail": f"Posted in #{name}", "output": {"messageId": str(message.id)}}


async def _create_task(
    db: AsyncSession,
    run: AutomationExecution,
    index: int,
    config: dict[str, Any],
    values: Values,
    who: Runner,
) -> dict[str, Any]:
    """Add a task to a project, as the person, who must be able to manage projects."""
    from janus_api.projects.planning import _active_member, _project
    from janus_api.projects.planning_models import ProjectTask

    if "projects:manage" not in who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot manage projects.")
    project_key = str(config.get("project") or "").strip()
    if not project_key:
        raise StepError("missing_config", "Set “project” to the project's key.")
    title = _fill(config.get("title"), values, "title")[:200]
    days = config.get("dueInDays", 1)
    if not isinstance(days, int) or isinstance(days, bool) or not 0 <= days <= 365:
        raise StepError("invalid_config", "“dueInDays” must be a whole number from 0 to 365.")
    try:
        project = await _project(db, run.tenant_id, project_key)
        assignee = config.get("assignee")
        assignee_id = await _active_member(
            db, run.tenant_id, str(assignee) if assignee is not None else None
        )
    except ApiError as error:
        raise StepError(error.code, error.message) from error
    key = f"workflow-run-{run.id}-{index}"
    task = await db.scalar(
        select(ProjectTask).where(
            ProjectTask.tenant_id == run.tenant_id, ProjectTask.external_key == key
        )
    )
    if task is None:
        task = ProjectTask(
            tenant_id=run.tenant_id,
            project_id=project.id,
            external_key=key,
            title=title,
            assignee_user_id=assignee_id,
            due_on=date.today() + timedelta(days=days),
            status="todo",
        )
        db.add(task)
        await db.flush()
        record(
            db,
            "project.task_created",
            user_id=who.user_id,
            tenant_id=run.tenant_id,
            details={"project_key": project_key, "task": key, "execution_id": run.id},
        )
    return {
        "detail": f"Added “{task.title}” to {project_key}, due {task.due_on.isoformat()}",
        "output": {"project": project_key, "taskKey": key},
    }


async def _update_lead_stage(
    db: AsyncSession,
    run: AutomationExecution,
    index: int,
    config: dict[str, Any],
    values: Values,
    who: Runner,
) -> dict[str, Any]:
    """Move the run's lead to a different pipeline stage."""
    from janus_api.crm.models import Lead

    if "leads:write" not in who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot update leads.")
    lead_id = run.event.get("lead_id")
    if not isinstance(lead_id, int):
        raise StepError("missing_record", "This run is not about a lead.")
    stage = str(config.get("stage") or "").strip()
    if not stage:
        raise StepError("missing_config", "Set “stage” to the pipeline stage.")
    lead = await db.scalar(
        select(Lead).where(Lead.tenant_id == run.tenant_id, Lead.id == lead_id).with_for_update()
    )
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    old_stage = lead.stage
    lead.stage = stage
    lead.last_activity_at = now()
    await db.flush()
    record(
        db,
        "lead.updated",
        user_id=who.user_id,
        tenant_id=run.tenant_id,
        details={"lead_id": lead_id, "from_stage": old_stage, "to_stage": stage},
    )
    return {
        "detail": f"Moved lead from {old_stage} to {stage}",
        "output": {"leadId": lead_id, "fromStage": old_stage, "toStage": stage},
    }


async def _assign_owner(
    db: AsyncSession,
    run: AutomationExecution,
    index: int,
    config: dict[str, Any],
    values: Values,
    who: Runner,
) -> dict[str, Any]:
    """Assign a team member as the lead's owner."""
    from janus_api.auth.models import User
    from janus_api.crm.models import Lead
    from janus_api.org import overview as org

    if "leads:assign" not in who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot assign leads.")
    lead_id = run.event.get("lead_id")
    if not isinstance(lead_id, int):
        raise StepError("missing_record", "This run is not about a lead.")
    owner_id_raw = config.get("ownerId")
    if not owner_id_raw or not str(owner_id_raw).isdigit():
        raise StepError("missing_config", "Set “ownerId” to the team member’s id.")
    owner_id = int(owner_id_raw)
    if await org.active_role(db, run.tenant_id, owner_id) is None:
        raise StepError("invalid_owner", "The chosen owner is not an active member.")
    lead = await db.scalar(
        select(Lead).where(Lead.tenant_id == run.tenant_id, Lead.id == lead_id).with_for_update()
    )
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    lead.owner_id = owner_id
    await db.flush()
    owner = await db.get(User, owner_id)
    owner_name = owner.name if owner else str(owner_id)
    record(
        db,
        "lead.assigned",
        user_id=who.user_id,
        tenant_id=run.tenant_id,
        details={
            "lead_id": lead_id,
            "owner_id": owner_id,
            "execution_id": run.id,
        },
    )
    return {
        "detail": f"Assigned to {owner_name}",
        "output": {"leadId": lead_id, "ownerId": owner_id, "ownerName": owner_name},
    }


async def _create_activity(
    db: AsyncSession,
    run: AutomationExecution,
    index: int,
    config: dict[str, Any],
    values: Values,
    who: Runner,
) -> dict[str, Any]:
    """Log a CRM activity (call, meeting, email, task, note) on the run's lead."""
    from janus_api.crm.models import Activity, Contact, Lead

    if "leads:write" not in who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot write to leads.")
    lead_id = run.event.get("lead_id")
    if not isinstance(lead_id, int):
        raise StepError("missing_record", "This run is not about a lead.")
    kind = str(config.get("activityType") or "").strip()
    if kind not in ("call", "meeting", "email", "task", "note"):
        raise StepError(
            "invalid_config",
            "Set “activityType” to call, meeting, email, task or note.",
        )
    subject = _fill(config.get("subject"), values, "subject")[:500]
    lead = await db.scalar(select(Lead).where(Lead.tenant_id == run.tenant_id, Lead.id == lead_id))
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == run.tenant_id, Contact.id == lead.contact_id)
    )
    if contact is None:
        raise StepError("record_missing", "The lead's contact no longer exists.")
    # One activity per run and step: a retried step finds the one it already made.
    key = f"workflow-run-{run.id}-{index}"
    existing = await db.scalar(
        select(Activity.id).where(Activity.tenant_id == run.tenant_id, Activity.source_key == key)
    )
    if existing is None:
        due_days = config.get("dueInDays")
        days = int(due_days) if isinstance(due_days, int) and 0 <= due_days <= 365 else 0
        logged = kind == "note"
        ts = now()
        activity = Activity(
            tenant_id=run.tenant_id,
            kind=kind,
            subject=subject,
            lead_id=lead_id,
            contact_id=lead.contact_id,
            owner_id=who.user_id,
            # The lead's owner does the work; an unassigned lead's task goes to the person the
            # automation runs as, so it is always on someone's list.
            assigned_to=lead.owner_id or who.user_id,
            created_by=who.user_id,
            crm_id=lead.crm_id,
            source="automation",
            source_key=key,
            due_at=None if logged else ts + timedelta(days=days),
            completed_at=ts if logged else None,
            completed_by=who.user_id if logged else None,
        )
        db.add(activity)
        lead.last_activity_at = ts
        await db.flush()
        record(
            db,
            "activity.created",
            user_id=who.user_id,
            tenant_id=run.tenant_id,
            details={
                "activity_id": activity.id,
                "kind": kind,
                "subject": subject,
                "lead_id": lead_id,
                "source": "automation",
            },
        )
    return {
        "detail": f"Logged {kind}: {subject}",
        "output": {"leadId": lead_id, "kind": kind, "subject": subject},
    }


async def _add_tag(
    db: AsyncSession,
    run: AutomationExecution,
    index: int,
    config: dict[str, Any],
    values: Values,
    who: Runner,
) -> dict[str, Any]:
    """Tag the run's lead, creating the tag if it does not exist yet."""
    from janus_api.crm.models import CrmTag, Lead, LeadTag

    if "leads:write" not in who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot update leads.")
    lead_id = run.event.get("lead_id")
    if not isinstance(lead_id, int):
        raise StepError("missing_record", "This run is not about a lead.")
    tag_name = _fill(config.get("tagName"), values, "tagName")[:50]
    lead = await db.scalar(select(Lead).where(Lead.tenant_id == run.tenant_id, Lead.id == lead_id))
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    tag = await db.scalar(
        select(CrmTag).where(CrmTag.tenant_id == run.tenant_id, CrmTag.name == tag_name)
    )
    if tag is None:
        tag = CrmTag(tenant_id=run.tenant_id, name=tag_name)
        db.add(tag)
        await db.flush()
    existing = await db.scalar(
        select(LeadTag).where(
            LeadTag.tenant_id == run.tenant_id,
            LeadTag.lead_id == lead_id,
            LeadTag.tag_id == tag.id,
        )
    )
    if existing is None:
        db.add(LeadTag(tenant_id=run.tenant_id, lead_id=lead_id, tag_id=tag.id))
        await db.flush()
    record(
        db,
        "lead.tagged",
        user_id=who.user_id,
        tenant_id=run.tenant_id,
        details={"lead_id": lead_id, "tag": tag_name, "execution_id": run.id},
    )
    return {
        "detail": f"Tagged with “{tag_name}”",
        "output": {"leadId": lead_id, "tagName": tag_name},
    }


async def _create_deal(
    db: AsyncSession,
    run: AutomationExecution,
    index: int,
    config: dict[str, Any],
    values: Values,
    who: Runner,
) -> dict[str, Any]:
    """Create a deal from the run's lead, converting it. Idempotent: a second call returns the
    existing deal."""
    from janus_api.crm.models import Contact, Deal, Lead

    if "leads:write" not in who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot create deals.")
    lead_id = run.event.get("lead_id")
    if not isinstance(lead_id, int):
        raise StepError("missing_record", "This run is not about a lead.")
    lead = await db.scalar(
        select(Lead).where(Lead.tenant_id == run.tenant_id, Lead.id == lead_id).with_for_update()
    )
    if lead is None:
        raise StepError("record_missing", "The lead no longer exists.")
    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == run.tenant_id, Contact.id == lead.contact_id)
    )
    if contact is None:
        raise StepError("record_missing", "The lead's contact no longer exists.")
    deal = await db.scalar(
        select(Deal).where(Deal.tenant_id == run.tenant_id, Deal.lead_id == lead_id)
    )
    if deal is not None:
        return {
            "detail": f"Deal already exists: {deal.name}",
            "output": {"dealId": deal.id, "leadId": lead_id, "name": deal.name},
        }
    name = config.get("name") or values.get("lead", {}).get("name") or "New deal"
    deal = Deal(
        tenant_id=run.tenant_id,
        crm_id=lead.crm_id,
        lead_id=lead_id,
        name=str(name)[:200],
        amount=Decimal(0),
        stage="new",
    )
    db.add(deal)
    old_stage = lead.stage
    lead.stage = "converted"
    lead.last_activity_at = now()
    await db.flush()
    record(
        db,
        "deal.created",
        user_id=who.user_id,
        tenant_id=run.tenant_id,
        details={
            "deal_id": deal.id,
            "lead_id": lead_id,
            "name": deal.name,
            "execution_id": run.id,
        },
    )
    record(
        db,
        "lead.updated",
        user_id=who.user_id,
        tenant_id=run.tenant_id,
        details={
            "lead_id": lead_id,
            "from_stage": old_stage,
            "to_stage": "converted",
        },
    )
    return {
        "detail": f"Created deal “{deal.name}”",
        "output": {"dealId": deal.id, "leadId": lead_id, "name": deal.name},
    }


def _chat(action: str) -> Any:
    async def step(
        db: AsyncSession,
        run: AutomationExecution,
        index: int,
        config: dict[str, Any],
        values: Values,
        who: Runner,
    ) -> dict[str, Any]:
        from janus_api.whatsapp import automation

        chat_id = run.event.get("conversation_id")
        if not isinstance(chat_id, int):
            raise StepError("missing_record", "This run is not about a chat.")

        def fill(key: str, value: Any) -> Any:
            if isinstance(value, str) and value.strip():
                return _fill(value, values, key)
            if isinstance(value, list):
                return [fill(key, item) for item in value]
            return value

        filled = {key: fill(key, value) for key, value in config.items()}
        try:
            return await automation.run_step(
                db, action, run.tenant_id, chat_id, filled, who.user_id, who.permissions, run
            )
        except automation.ChatStepError as error:
            raise StepError(error.code, error.message) from error

    return step


HANDLERS = {
    "send_notification": _send_notification,
    "create_task": _create_task,
    "update_lead_stage": _update_lead_stage,
    "assign_owner": _assign_owner,
    "create_activity": _create_activity,
    "add_tag": _add_tag,
    "create_deal": _create_deal,
    **{action: _chat(action) for action in CHAT_ACTIONS},
}


async def carry_out(db: AsyncSession, run: AutomationExecution) -> None:
    """Carry out a claimed run from its next step until it ends or waits for an approval."""
    workflow = await db.get(AutomationWorkflow, run.workflow_id)
    result: dict[str, Any] = dict(run.result or {})
    steps: list[dict[str, Any]] = list(result.get("steps", []))
    result.setdefault("started_at", now().isoformat())

    def finish(status: str, error: dict[str, str] | None = None) -> None:
        if error:
            result["error"] = error
        result["steps"] = steps
        run.result, run.status, run.completed_at = result, status, now()

    if workflow is None or workflow.status == "archived":
        finish("failed", {"code": "workflow_gone", "message": "This workflow was archived."})
        return
    actions = list(workflow.actions or [])
    if refusals(actions):
        refused = refused_result(actions)
        steps.extend(refused["steps"])
        finish("refused", refused["error"])
        return
    # A fresh approval covers the approval step it was waiting at (or a leading one).
    approved_now = run.status == "approved"
    try:
        who = await _runner(db, run, workflow)
        values = await _context(db, run)
    except StepError as error:
        finish("failed", {"code": error.code, "message": error.message})
        return
    result["acted_as"] = str(who.user_id)
    # Audit rows, and anything else a step writes, are written as that person.
    await set_context(db, tenant_id=run.tenant_id, user_id=who.user_id)
    values["workflow"] = {"name": workflow.name}
    for index in range(int(result.get("next_index", 0)), len(actions)):
        step = actions[index] if isinstance(actions[index], dict) else {}
        action, module = step_action(step)
        entry: dict[str, Any] = {
            "index": index,
            "id": str(step.get("id", index)),
            "action": action,
            "module": module,
            "title": str(step.get("title") or action.replace("_", " ")),
        }
        result["next_index"] = index + 1
        if step.get("disabled") is True:
            steps.append({**entry, "status": "skipped", "detail": "Step is disabled"})
            continue
        if action == "approval":
            if not approved_now:
                result["next_index"] = index
                result["waiting_at"] = entry["id"]
                result["steps"] = steps
                run.result, run.status = result, "pending_approval"
                return
            approved_now = False
            steps.append(
                {**entry, "status": "approved", "detail": f"Approved by user {run.approved_by}"}
            )
            continue
        raw_config = step.get("config")
        config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
        try:
            async with db.begin_nested():
                outcome = await HANDLERS[action](db, run, index, config, values, who)
        except StepError as error:
            steps.append(
                {
                    **entry,
                    "status": "failed",
                    "error": {"code": error.code, "message": error.message},
                }
            )
            finish("failed", {"code": error.code, "message": f"Step {index + 1} failed."})
            return
        except Exception as error:  # A step must never leave its run claimed forever.
            logging.getLogger("janus").error(
                json.dumps(
                    {
                        "event": "workflow_step_crashed",
                        "execution_id": run.id,
                        "exception_type": type(error).__name__,
                    }
                )
            )
            steps.append(
                {
                    **entry,
                    "status": "failed",
                    "error": {
                        "code": "step_crashed",
                        "message": "This step hit an internal error.",
                    },
                }
            )
            finish("failed", {"code": "step_crashed", "message": f"Step {index + 1} failed."})
            return
        steps.append({**entry, "status": "done", **outcome, "finishedAt": now().isoformat()})
    result.pop("waiting_at", None)
    finish("completed")


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    async with factory() as db, db.begin():
        claim = (
            await db.execute(text("SELECT * FROM public.claim_automation_execution()"))
        ).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        run = await db.get(AutomationExecution, claim.id)
        if run is None:
            raise RuntimeError("Claimed workflow run is missing")
        await carry_out(db, run)
        acted_as = (run.result or {}).get("acted_as")
        record(
            db,
            "business.automation_run_finished",
            user_id=int(acted_as) if acted_as else None,
            tenant_id=run.tenant_id,
            details={"execution_id": run.id, "status": run.status},
        )
        return True
