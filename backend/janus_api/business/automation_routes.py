"""Workflows: the editor's catalog, drafts and published versions, test runs on a real record, and
run history people can act on (retry, cancel, reject), with failure notices and stats.

Reading workflows and their runs needs `automations:manage`; people who approve runs
(`approvals:manage`) may also list runs, so they can see what waits for them.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import Select, and_, case, false, func, or_, select, update

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.business import access, engine, schemas, service
from janus_api.business.models import (
    AutomationExecution,
    AutomationFolder,
    AutomationNotice,
    AutomationWorkflow,
    AutomationWorkflowVersion,
    BusinessWorkspace,
)
from janus_api.business.overview import FAILED
from janus_api.business.templates import TEMPLATES
from janus_api.core.deps import Db, request_ip, require, require_any
from janus_api.core.errors import ApiError
from janus_api.core.phones import phone_like
from janus_api.core.security import now

router = APIRouter(tags=["Workflows"])  # Included under /v1 by business/router.py.
Automations = Annotated[Actor, Depends(require("automations:manage"))]
Approvers = Annotated[Actor, Depends(require("approvals:manage"))]
RunReaders = Annotated[Actor, Depends(require_any("automations:manage", "approvals:manage"))]
FigureReaders = Annotated[Actor, Depends(require_any("automations:manage", "reports:read"))]
# The editor's catalog: also read by the AI Agents page (an agent is a workflow).
CatalogReaders = Annotated[Actor, Depends(require_any("automations:manage", "agents:manage"))]

MODULE_LABELS = {
    "crm_sales": "CRM & Sales",
    "hr_people": "HR & People",
    "finance_accounting": "Finance & Accounting",
    "projects_delivery": "Projects & Delivery",
    "customer_support": "Customer Support & Success",
    "operations_inventory": "Operations & Inventory",
    "it_infrastructure": "IT & Infrastructure",
    "communication": "Team Chat",
    "logic": "Logic",
}
# Runs that are not a real run of a published workflow: never counted.
NOT_RUNS = ("dry_run", "test")
WAITING = ("pending_approval", "waiting")
LINKS = {
    "quote_id": "/quotes?quote={}",
    "deal_id": "/deals/{}",
    "lead_id": "/leads/{}",
    "conversation_id": "/inbox?c={}",
    "ticket_id": "/tickets/{}",
}
ORDER = (
    "quote_id",
    "deal_id",
    "conversation_id",
    "lead_id",
    "ticket_id",
    "fund_request_id",
    "credit_note_id",
)
WORDS = {
    "quote_id": "Quote",
    "deal_id": "Deal",
    "lead_id": "Lead",
    "conversation_id": "Chat",
    "ticket_id": "Ticket",
    "fund_request_id": "Spend request",
    "credit_note_id": "Credit note",
}


# --- Shapes -------------------------------------------------------------------------------------


def modules_of(trigger: dict[str, Any], actions: list[Any]) -> list[str]:
    """The modules a workflow touches: its trigger's and its steps'."""
    found = [str(engine.TRIGGERS.get(str(trigger.get("type") or ""), {}).get("module") or "")]
    for _, step in engine.walk(actions, skip_disabled=False):
        action, module = engine.step_action(step)
        found.append(module or str(engine.STEPS.get(action, {}).get("module") or ""))
    return [m for m in dict.fromkeys(found) if m and m not in ("logic", "business", "")]


async def _names(db: Db, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.name).where(User.id.in_(ids)))
    return {int(row.id): str(row.name) for row in rows.all()}


def _same(item: AutomationWorkflow, version: AutomationWorkflowVersion | None) -> bool:
    return version is not None and (
        (item.trigger or {}) == (version.trigger or {})
        and (item.actions or []) == (version.actions or [])
        and bool(item.requires_approval) == bool(version.requires_approval)
    )


def has_ai_steps(actions: list[Any]) -> bool:
    return any(
        engine.STEPS.get(engine.step_action(step)[0], {}).get("ai")
        for _, step in engine.walk(actions)
    )


NO_AI_KEY = (
    "AI steps need the company's AI key. Until one is added in AI settings, they are skipped and "
    "each run says so."
)


async def workflows_out(db: Db, items: list[AutomationWorkflow]) -> list[schemas.WorkflowOut]:
    live: dict[int, AutomationWorkflowVersion] = {}
    key_missing = False
    if any(has_ai_steps(item.actions or []) for item in items):
        from janus_api.knowledge.service import provider

        key_missing = await provider(db) is None
    pairs = [(item.id, item.live_version) for item in items if item.live_version is not None]
    if pairs:
        rows = await db.scalars(
            select(AutomationWorkflowVersion).where(
                or_(
                    *(
                        and_(
                            AutomationWorkflowVersion.workflow_id == wid,
                            AutomationWorkflowVersion.version == number,
                        )
                        for wid, number in pairs
                    )
                )
            )
        )
        live = {row.workflow_id: row for row in rows.all()}
    names = await _names(
        db,
        {int(i.run_as_user_id) for i in items if i.run_as_user_id}
        | {int(i.owner_id or i.created_by) for i in items},
    )
    out = []
    for item in items:
        version = live.get(item.id)
        owner = int(item.owner_id or item.created_by)
        out.append(
            schemas.WorkflowOut(
                id=str(item.id),
                name=item.name,
                description=item.description,
                status=item.status,
                trigger=item.trigger,
                actions=item.actions,
                requiresApproval=item.requires_approval,
                workspaceId=str(item.workspace_id) if item.workspace_id else None,
                folderId=str(item.folder_id) if item.folder_id else None,
                updatedAt=item.__dict__.get("updated_at"),
                problems=engine.problems(item.trigger, item.actions or []),
                liveVersion=item.live_version,
                draftChanged=item.live_version is not None and not _same(item, version),
                runAs={
                    "id": str(item.run_as_user_id),
                    "name": names.get(int(item.run_as_user_id), ""),
                }
                if item.run_as_user_id
                else None,
                ownerId=str(owner),
                ownerName=names.get(owner),
                failureStreak=item.failure_streak or 0,
                pausedReason=item.paused_reason if item.status == "paused" else None,
                messagesCustomers=engine.has_outbound(item.actions or [])
                or engine.has_outbound(version.actions if version else []),
                modules=modules_of(item.trigger or {}, item.actions or []),
                warnings=[NO_AI_KEY] if key_missing and has_ai_steps(item.actions or []) else [],
            )
        )
    return out


async def workflow_out(db: Db, item: AutomationWorkflow) -> schemas.WorkflowOut:
    await db.flush()
    await db.refresh(item)
    return (await workflows_out(db, [item]))[0]


def _subject(event: dict[str, Any], result: dict[str, Any]) -> tuple[str, str | None]:
    """The run's record in words, and the page it opens on."""
    link = None
    for key in ORDER:
        value = event.get(key)
        if isinstance(value, int):
            link = LINKS[key].format(value) if key in LINKS else None
            break
    subject = result.get("subject")
    if subject:
        return str(subject), link
    for key in ORDER:
        value = event.get(key)
        if isinstance(value, int):
            return f"{WORDS[key]} #{value}", link
    return "Started by hand", None


def execution_out(item: AutomationExecution, name: str | None = None) -> schemas.ExecutionOut:
    result = item.result or {}
    subject, link = _subject(item.event or {}, result)
    error = result.get("error")
    return schemas.ExecutionOut(
        id=str(item.id),
        workflowId=str(item.workflow_id),
        workflowName=name,
        status=item.status,
        event=item.event,
        result=result,
        approvedBy=str(item.approved_by) if item.approved_by else None,
        createdAt=item.created_at,
        completedAt=item.completed_at,
        recordRef={key: item.event[key] for key in ORDER if key in item.event} or None,
        steps=list(result.get("steps", [])),
        startedAt=item.created_at,
        endedAt=item.completed_at,
        version=item.version,
        subject=subject,
        link=link,
        actedAs=result.get("acted_as_name") or None,
        wakeAt=item.wake_at,
        error=str(error.get("message"))
        if isinstance(error, dict) and error.get("message")
        else None,
    )


# --- Loading and checks -------------------------------------------------------------------------


async def _workflow(
    db: Db, actor: Actor, workflow_id: int, *, lock: bool = False
) -> AutomationWorkflow:
    query = select(AutomationWorkflow).where(
        AutomationWorkflow.id == workflow_id,
        AutomationWorkflow.tenant_id == actor.session.tenant_id,
        AutomationWorkflow.status != "archived",
    )
    item = await db.scalar(query.with_for_update() if lock else query)
    if item is None:
        raise ApiError("not_found", "Workflow not found.", 404)
    await service.ensure_workspace_access(
        db, actor.session.tenant_id, actor.user.id, item.workspace_id
    )
    return item


async def _visible(db: Db, actor: Actor) -> Any:
    workspace_ids = await service.accessible_workspace_ids(
        db, actor.session.tenant_id, actor.user.id
    )
    return or_(
        AutomationWorkflow.workspace_id.is_(None),
        AutomationWorkflow.workspace_id.in_(workspace_ids),
    )


def _refuse_unsupported(actions: list[Any]) -> None:
    """Refuse to run a workflow with a step Janus would not carry out, naming each such step."""
    refused = engine.refusals(actions)
    if refused:
        steps = "; ".join(f"{item['label'].lower()}: {item['reason']}" for item in refused)
        raise ApiError("unsupported_steps", f"Janus cannot run this workflow. {steps}", 422)


def _check_ready(item: AutomationWorkflow) -> None:
    _refuse_unsupported(item.actions or [])
    found = engine.problems(item.trigger, item.actions or [])
    if found:
        raise ApiError("not_ready", "Finish setting it up first. " + " ".join(found), 422)


def _check_trigger(actor: Actor, trigger: dict[str, Any] | None) -> None:
    """Runs act as the person who publishes and show them the record a workflow starts from, so
    nobody builds one on a record they may not open by hand (a spend request without Finance)."""
    kind = str((trigger or {}).get("type") or "")
    if engine.may_start(kind, actor.permissions):
        return
    spec = engine.TRIGGERS[kind]
    raise ApiError(
        "trigger_closed",
        f"“{spec['label']}” starts from a {engine.RECORD_WORDS[str(spec['record'])]}, and your "
        f"role cannot open {access.NAMES[str(spec['module'])]}. Choose another trigger, or ask "
        "someone who can open it to build this workflow.",
        422,
    )


async def _check_permissions(
    db: Db, actor: Actor, trigger: dict[str, Any] | None, actions: list[Any]
) -> None:
    """The publisher becomes the person runs act as, so they must be able to open the record it
    starts from and do every step, and an Assign the lead step must name someone they may give
    leads to."""
    _check_trigger(actor, trigger)
    missing = engine.missing_permissions(actions, set(actor.permissions))
    if missing:
        raise ApiError(
            "publisher_cannot",
            "Runs act as the person who publishes, and you cannot "
            + ", ".join(missing)
            + ". Ask someone who can to publish it, or remove those steps.",
            422,
        )
    await _check_hidden_fields(db, actor, actions)
    await _check_assignees(db, actor, actions)


async def _check_hidden_fields(db: Db, actor: Actor, actions: list[Any]) -> None:
    """Runs act as the publisher, so an If/else or wait may not read a field hidden from them."""
    from janus_api.crm.field_security import hidden_for

    hidden = await hidden_for(db, actor.session.tenant_id, actor.user.id)
    for path, step in engine.walk(actions):
        unseen = engine.hidden_reads(engine.step_action(step)[0], engine._config(step), hidden)
        if unseen:
            raise ApiError(
                "field_hidden",
                f"{engine.path_label(path)}: your role can't see {', '.join(unseen)}, so this "
                "step can't use it. Ask someone who can see it to publish, or change the step.",
                422,
            )


async def assignable_owners(db: Db, actor: Actor) -> list[tuple[int, str]]:
    """The people this person may give a lead to, as on the screen: everyone for owners and
    admins, else themselves and their team."""
    from janus_api.crm.service import visible_owners
    from janus_api.org.service import active_people

    people = await active_people(db, actor.session.tenant_id)
    reach = await visible_owners(
        db, actor.session.tenant_id, actor.user.id, sorted(actor.permissions)
    )
    return [(uid, name) for uid, name, _ in people if reach is None or uid in reach]


async def _check_assignees(db: Db, actor: Actor, actions: list[Any]) -> None:
    chosen = [
        (path, str(engine._config(step).get("ownerId") or ""))
        for path, step in engine.walk(actions)
        if engine.step_action(step)[0] in ("assign_owner", "update_deal")
    ]
    chosen = [(path, value) for path, value in chosen if value.isdigit()]
    if not chosen:
        return
    allowed = dict(await assignable_owners(db, actor))
    names = await _names(db, {int(value) for _, value in chosen})
    for path, value in chosen:
        if int(value) not in allowed:
            who = names.get(int(value), "The chosen person")
            raise ApiError(
                "outside_team",
                f"{engine.path_label(path)}: {who} is not in your team, so runs acting as you "
                "could never give them a lead or deal. Choose someone in your team.",
                422,
            )


async def _publish(
    db: Db, actor: Actor, item: AutomationWorkflow, note: str, ip: str | None
) -> AutomationWorkflowVersion:
    _check_ready(item)
    await _check_permissions(db, actor, item.trigger, item.actions or [])
    number = (
        int(
            await db.scalar(
                select(func.coalesce(func.max(AutomationWorkflowVersion.version), 0)).where(
                    AutomationWorkflowVersion.workflow_id == item.id
                )
            )
            or 0
        )
        + 1
    )
    version = AutomationWorkflowVersion(
        tenant_id=item.tenant_id,
        workflow_id=item.id,
        version=number,
        trigger=dict(item.trigger or {}),
        actions=list(item.actions or []),
        requires_approval=bool(item.requires_approval),
        run_as_user_id=actor.user.id,
        published_by=actor.user.id,
        change_note=note[:500],
    )
    db.add(version)
    item.live_version = number
    item.run_as_user_id = actor.user.id
    item.status = "active"
    item.failure_streak = 0
    item.paused_reason = None
    await db.flush()
    record(
        db,
        "business.automation_published",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=ip,
        details={"workflow_id": item.id, "version": number, "change_note": note},
    )
    return version


async def _restamp(db: Db, actor: Actor, item: AutomationWorkflow, ip: str | None) -> None:
    """Switch the live version on as a new version with the same trigger and steps (not the
    draft), whose runs act as the person switching it on. They must be able to do every step,
    exactly as when publishing."""
    live = await db.scalar(
        select(AutomationWorkflowVersion).where(
            AutomationWorkflowVersion.workflow_id == item.id,
            AutomationWorkflowVersion.version == item.live_version,
        )
    )
    if live is None:
        raise ApiError("version_gone", "The live version of this workflow no longer exists.", 409)
    _refuse_unsupported(live.actions or [])
    await _check_permissions(db, actor, live.trigger, live.actions or [])
    number = (
        int(
            await db.scalar(
                select(func.coalesce(func.max(AutomationWorkflowVersion.version), 0)).where(
                    AutomationWorkflowVersion.workflow_id == item.id
                )
            )
            or 0
        )
        + 1
    )
    before = int(item.run_as_user_id or 0)
    previous = (await _names(db, {before})).get(before, "") if before else ""
    note = f"Switched on by {actor.user.name}; runs now act as them" + (
        f" instead of {previous}" if previous else ""
    )
    db.add(
        AutomationWorkflowVersion(
            tenant_id=item.tenant_id,
            workflow_id=item.id,
            version=number,
            trigger=dict(live.trigger or {}),
            actions=list(live.actions or []),
            requires_approval=bool(live.requires_approval),
            run_as_user_id=actor.user.id,
            published_by=actor.user.id,
            change_note=note[:500],
        )
    )
    item.live_version = number
    item.run_as_user_id = actor.user.id
    item.status, item.failure_streak, item.paused_reason = "active", 0, None
    await db.flush()
    record(
        db,
        "business.automation_published",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=ip,
        details={"workflow_id": item.id, "version": number, "change_note": note},
    )


def _apply_draft(item: AutomationWorkflow, data: schemas.WorkflowUpdate) -> None:
    for key, value in (
        ("name", data.name),
        ("description", data.description),
        ("trigger", data.trigger),
        ("actions", data.actions),
        ("requires_approval", data.requiresApproval),
    ):
        if value is not None:
            setattr(item, key, value)


async def _check_owner(db: Db, tenant_id: int, owner_id: int | None) -> None:
    from janus_api.org.service import active_member

    if owner_id is not None and not await active_member(db, tenant_id, owner_id):
        raise ApiError("invalid_owner", "The owner must be an active member of the company.", 422)


# --- Catalog and templates ----------------------------------------------------------------------


@router.get("/business/automation-catalog")
async def automation_catalog(
    actor: CatalogReaders, db: Db, module: Annotated[str | None, Query(max_length=40)] = None
) -> dict[str, Any]:
    """What the editor offers, from the runner's own registry: how a workflow can start (and the
    record each gives), every step (what it needs, who may run it), the fields of each record
    for text and If/else rules, and the choices those fields take. With `module`, only that
    workspace's triggers (and starting by hand): HR does not offer a deal being won."""
    from janus_api.crm import crm_workspace
    from janus_api.crm.models import CrmWorkspace

    tenant_id = actor.session.tenant_id
    switched_on = set(
        (
            await db.scalars(
                select(BusinessWorkspace.workspace_type).where(
                    BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.status == "active"
                )
            )
        ).all()
    )
    workspaces = (
        await db.execute(
            select(CrmWorkspace.id, CrmWorkspace.name)
            .where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.active.is_(True))
            .order_by(CrmWorkspace.is_default.desc(), CrmWorkspace.name)
        )
    ).all()
    deal_stages = await crm_workspace.stages_for(db, tenant_id, None)
    assignable = await assignable_owners(db, actor)
    approver_ids = await engine.approvers(db, tenant_id, None)
    approver_names = await _names(db, set(approver_ids))
    steps = [
        {
            "type": key,
            "label": spec["label"],
            "hint": spec.get("hint", ""),
            "module": spec["module"],
            "group": spec["group"],
            "needs": spec.get("needs"),
            "permissions": list(spec.get("permissions", ())),
            "outbound": bool(spec.get("outbound")),
            "ai": bool(spec.get("ai")),
            "supported": True,
        }
        for key, spec in engine.STEPS.items()
    ]
    from janus_api.business import workflow_ai
    from janus_api.knowledge.service import provider

    ai_key = await provider(db) is not None
    return {
        "modules": [
            {"id": key, "label": label, "connected": key in switched_on}
            for key, label in MODULE_LABELS.items()
            if key not in ("communication", "logic")
        ],
        "triggers": [
            {
                "type": key,
                "label": spec["label"],
                "record": spec["record"],
                "gives": list(spec["gives"]),
                "module": spec["module"],
                "group": spec["group"],
                "filters": list(spec.get("filters", ())),
            }
            for key, spec in engine.TRIGGERS.items()
            if (not module or spec["module"] in (module, ""))
            and engine.may_start(key, actor.permissions)
        ],
        "actions": steps,
        "fields": {
            record_name: [{"key": key, "label": label, "type": kind} for key, label, kind in rows]
            for record_name, rows in engine.FIELDS.items()
        },
        "records": engine.RECORD_WORDS,
        # About the person asking, who becomes the person runs act as when they publish.
        "you": {
            # False for a manager: their workflows act only on their team's and unassigned
            # records, and runs on anyone else's are skipped.
            "wholeCompany": "leads:read_all" in actor.permissions,
            "canApprove": "approvals:manage" in actor.permissions,
        },
        "approvers": sorted(approver_names.get(uid, "") for uid in approver_ids),
        "operators": [
            {
                "op": op,
                "label": label,
                "types": [t for t, ops in engine.OPERATORS_FOR.items() if op in ops],
            }
            for op, label in engine.OPERATORS.items()
        ],
        "waitUntil": [
            {"field": target, "label": engine.FIELD_LABELS[tuple(target.split("."))]}  # type: ignore[index]
            for target in engine.WAIT_UNTIL
        ],
        "choices": {
            "lead.source": [{"value": k, "label": v} for k, v in engine.SOURCE_LABELS.items()],
            "lead.stage": [
                {"value": k, "label": v}
                for k, v in {**engine.LEAD_STAGES, "converted": "Converted"}.items()
            ],
            "leadStageTargets": [{"value": k, "label": v} for k, v in engine.LEAD_STAGES.items()],
            "lead.grade": [{"value": k, "label": k.capitalize()} for k in ("hot", "warm", "cold")],
            "deal.stage": [
                {"value": str(s["key"]), "label": str(s.get("label") or s["key"])}
                for s in deal_stages
            ],
            "deal.forecast": [
                {"value": v, "label": v.replace("_", " ").capitalize()}
                for v in ("pipeline", "best_case", "commit", "closed", "omitted")
            ],
            "quote.status": [{"value": k, "label": v} for k, v in engine.QUOTE_STATUS.items()],
            "workspace": [{"value": str(row.id), "label": row.name} for row in workspaces],
            "lead.workspace": [{"value": str(row.id), "label": row.name} for row in workspaces],
            "deal.workspace": [{"value": str(row.id), "label": row.name} for row in workspaces],
            "chat.channel": [
                {"value": "WhatsApp", "label": "WhatsApp"},
                {"value": "Email", "label": "Email"},
            ],
            "ticket.priority": [
                {"value": v, "label": v.capitalize()} for v in ("low", "normal", "high", "urgent")
            ],
            "assignableOwners": [{"value": str(uid), "label": name} for uid, name in assignable],
            "lostCategory": [
                {"value": v, "label": v.replace("_", " ").capitalize()}
                for v in engine.LOST_CATEGORIES
            ],
            # When a schedule runs, and which records it runs for.
            "weekday": [{"value": str(i), "label": day} for i, day in enumerate(engine.WEEKDAYS)],
            "scheduleLeads": [
                {"value": k, "label": v} for k, v in engine.SCHEDULE_MATCHES["lead"].items()
            ],
            "scheduleDeals": [
                {"value": k, "label": v} for k, v in engine.SCHEDULE_MATCHES["deal"].items()
            ],
            # Who a Notify a person or Send an email step is for, besides a chosen member.
            "recipients": [{"value": k, "label": v} for k, v in engine.RECIPIENTS.items()],
        },
        "timezone": await _company_timezone(db, tenant_id),
        # AI steps: whether the company has an AI key, the tools an "AI decides" step or an agent
        # may be given (each with a permission mode), and where extracted values may be saved.
        "aiKey": ai_key,
        "aiTools": [
            {
                "key": key,
                "label": spec["label"],
                "hint": spec["hint"],
                "write": spec["write"],
                "needs": spec["needs"],
                "permissions": list(spec["permissions"]),
            }
            for key, spec in workflow_ai.TOOLS.items()
        ],
        "aiSaveTo": [{"value": k, "label": v} for k, v in workflow_ai.SAVE_TO.items()],
    }


async def _company_timezone(db: Db, tenant_id: int) -> str:
    from janus_api.org.models import Tenant

    return str(await db.scalar(select(Tenant.timezone).where(Tenant.id == tenant_id)) or "")


@router.get("/business/automation-templates", response_model=list[schemas.TemplateOut])
async def automation_templates(actor: Automations) -> list[schemas.TemplateOut]:
    return [
        item
        for item in TEMPLATES
        if engine.may_start(str(item.trigger.get("type") or ""), actor.permissions)
    ]


# --- Figures ------------------------------------------------------------------------------------


@router.get("/business/automation-analytics")
async def automation_analytics(
    actor: FigureReaders, db: Db, days: Annotated[int, Query(ge=1, le=366)] = 30
) -> dict[str, Any]:
    """Run counts for the company over a period, by status. Test runs are not runs."""
    start = datetime.now(UTC) - timedelta(days=days)
    rows = (
        await db.execute(
            select(AutomationExecution.status, func.count(AutomationExecution.id))
            .where(
                AutomationExecution.tenant_id == actor.session.tenant_id,
                AutomationExecution.created_at >= start,
                AutomationExecution.status.not_in(NOT_RUNS),
            )
            .group_by(AutomationExecution.status)
        )
    ).all()
    counts: dict[str, int] = {str(r[0]): int(r[1]) for r in rows}
    total = sum(counts.values())
    completed = counts.get("completed", 0)
    failed = sum(counts.get(s, 0) for s in FAILED)
    finished = completed + failed
    return {
        "total": total,
        "completed": completed,
        "failed": failed,
        "waiting": sum(counts.get(s, 0) for s in WAITING),
        "pendingApproval": counts.get("pending_approval", 0),
        "queued": counts.get("queued", 0) + counts.get("approved", 0),
        "cancelled": counts.get("cancelled", 0) + counts.get("rejected", 0),
        "successRate": f"{completed / finished * 100:.1f}" if finished else None,
        "byStatus": counts,
        "days": days,
    }


@router.get("/business/automations/stats", response_model=list[schemas.WorkflowStats])
async def automation_stats(
    actor: Automations, db: Db, days: Annotated[int, Query(ge=1, le=90)] = 7
) -> list[schemas.WorkflowStats]:
    """Per workflow, counted in the database: runs, completed and failed in the period, runs
    waiting now (whenever they started), the last run and the last failure. Test runs excluded."""
    tenant_id = actor.session.tenant_id
    start = datetime.now(UTC) - timedelta(days=days)
    in_period = AutomationExecution.created_at >= start
    rows = (
        await db.execute(
            select(
                AutomationExecution.workflow_id,
                func.count().filter(in_period),
                func.count().filter(in_period, AutomationExecution.status == "completed"),
                func.count().filter(in_period, AutomationExecution.status.in_(FAILED)),
                func.count().filter(AutomationExecution.status.in_(WAITING)),
                func.max(AutomationExecution.created_at),
                func.max(case((AutomationExecution.status.in_(FAILED), AutomationExecution.id))),
            )
            .where(
                AutomationExecution.tenant_id == tenant_id,
                AutomationExecution.status.not_in(NOT_RUNS),
            )
            .group_by(AutomationExecution.workflow_id)
        )
    ).all()
    last_failed = [int(row[6]) for row in rows if row[6] is not None]
    errors: dict[int, str] = {}
    if last_failed:
        for run in (
            await db.scalars(
                select(AutomationExecution).where(AutomationExecution.id.in_(last_failed))
            )
        ).all():
            message = (run.result or {}).get("error", {})
            errors[run.id] = (
                str(message.get("message") if isinstance(message, dict) else "")
                or "The run failed."
            )
    return [
        schemas.WorkflowStats(
            workflowId=str(row[0]),
            runs=int(row[1]),
            completed=int(row[2]),
            failed=int(row[3]),
            waiting=int(row[4]),
            lastRunAt=row[5],
            lastError=errors.get(int(row[6])) if row[6] is not None else None,
        )
        for row in rows
    ]


# --- Notices ------------------------------------------------------------------------------------


@router.get("/business/automation-notices", response_model=list[schemas.NoticeOut])
async def automation_notices(actor: RunReaders, db: Db) -> list[schemas.NoticeOut]:
    """Unread notices for the person: their workflows' failures, automatic pauses and runs that
    did nothing, and runs waiting for their approval."""
    rows = (
        await db.execute(
            select(AutomationNotice, AutomationWorkflow.name)
            .join(AutomationWorkflow, AutomationWorkflow.id == AutomationNotice.workflow_id)
            .where(
                AutomationNotice.tenant_id == actor.session.tenant_id,
                AutomationNotice.user_id == actor.user.id,
                AutomationNotice.read_at.is_(None),
                # An approval someone has decided no longer waits for anyone.
                or_(
                    AutomationNotice.kind != "approval",
                    service.awaiting_approval(AutomationNotice.execution_id),
                ),
            )
            .order_by(AutomationNotice.id.desc())
            .limit(20)
        )
    ).all()
    return [
        schemas.NoticeOut(
            id=str(notice.id),
            workflowId=str(notice.workflow_id),
            workflowName=name,
            executionId=str(notice.execution_id) if notice.execution_id else None,
            kind=notice.kind,
            message=notice.message,
            createdAt=notice.created_at,
        )
        for notice, name in rows
    ]


@router.post("/business/automation-notices/read", status_code=204)
async def read_notices(
    actor: RunReaders, db: Db, workflowId: Annotated[int | None, Query()] = None
) -> Response:
    query = update(AutomationNotice).where(
        AutomationNotice.tenant_id == actor.session.tenant_id,
        AutomationNotice.user_id == actor.user.id,
        AutomationNotice.read_at.is_(None),
    )
    if workflowId is not None:
        query = query.where(AutomationNotice.workflow_id == workflowId)
    await db.execute(query.values(read_at=now()))
    return Response(status_code=204)


# --- Records to test on -------------------------------------------------------------------------


@router.get("/business/automation-records", response_model=list[schemas.RecordOption])
async def automation_records(
    actor: Automations,
    db: Db,
    type: Annotated[schemas.RecordType, Query()],
    q: Annotated[str, Query(max_length=80)] = "",
) -> list[schemas.RecordOption]:
    """Recent records of one kind, or those matching a search, to test a workflow on."""
    from janus_api.crm import field_security

    # The picker lists CRM records, so it follows the asker's field access as the CRM lists do.
    with field_security.use(await field_security.policy_for(db, actor)):
        return await _record_options(actor, db, type, q)


async def _record_options(
    actor: Actor, db: Db, type: schemas.RecordType, q: str
) -> list[schemas.RecordOption]:
    from janus_api.crm.crm_access import crm_scope
    from janus_api.crm.field_security import (
        contact_label,
        current,
        scrub_text,
        searchable,
        text_like,
    )
    from janus_api.crm.models import Contact, CrmQuote, Deal, Lead

    hidden = current().hidden
    tenant_id = actor.session.tenant_id
    like = f"%{q.strip()}%"
    term = q.strip()
    # Only records the person may see: a manager tests on his team's work.
    scope = await crm_scope(db, tenant_id, actor.user.id, actor.permissions)
    if type == "lead":
        lead_query = (
            select(Lead.id, Contact.name, Contact.company, Lead.stage, Lead.source)
            .join(Contact, Contact.id == Lead.contact_id)
            .where(Lead.tenant_id == tenant_id, *scope.leads())
        )
        if term:
            lead_query = lead_query.where(
                or_(
                    text_like(Contact.name, like),
                    text_like(Contact.company, like),
                    Contact.phone_e164.ilike(phone_like(term)) if searchable("phone") else false(),
                )
            )
        return [
            schemas.RecordOption(
                id=str(r.id),
                label=scrub_text(r.name or "New lead", hidden),
                detail=" · ".join(
                    x
                    for x in (
                        r.company and scrub_text(r.company, hidden),
                        r.stage.capitalize(),
                        engine.SOURCE_LABELS.get(r.source, r.source),
                    )
                    if x
                ),
            )
            for r in (await db.execute(lead_query.order_by(Lead.id.desc()).limit(20))).all()
        ]
    if type == "deal":
        deal_query = (
            select(Deal.id, Deal.name, Deal.amount, Deal.stage, Contact.name.label("contact"))
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .join(Contact, Contact.id == Lead.contact_id)
            .where(Deal.tenant_id == tenant_id, *scope.deals())
        )
        if term:
            deal_query = deal_query.where(
                or_(text_like(Deal.name, like), text_like(Contact.name, like))
            )
        return [
            schemas.RecordOption(
                id=str(r.id),
                label=scrub_text(r.name, hidden),
                detail=" · ".join(
                    x
                    for x in (
                        engine.rupees(r.amount) if "amount" not in hidden else "",
                        r.stage.replace("_", " "),
                        r.contact and scrub_text(r.contact, hidden),
                    )
                    if x
                ),
            )
            for r in (await db.execute(deal_query.order_by(Deal.id.desc()).limit(20))).all()
        ]
    if type == "quote":
        quote_query = (
            select(CrmQuote.id, CrmQuote.number, CrmQuote.status, CrmQuote.total, Deal.name)
            .join(Deal, (Deal.id == CrmQuote.deal_id) & (Deal.tenant_id == CrmQuote.tenant_id))
            .where(CrmQuote.tenant_id == tenant_id, *scope.deals())
        )
        if term:
            quote_query = quote_query.where(
                or_(CrmQuote.number.ilike(like), text_like(Deal.name, like))
            )
        return [
            schemas.RecordOption(
                id=str(r.id),
                label=scrub_text(f"{r.number} · {r.name}", hidden),
                detail=" · ".join(
                    x
                    for x in (
                        engine.QUOTE_STATUS.get(r.status, r.status),
                        engine.rupees(r.total) if "amount" not in hidden else "",
                    )
                    if x
                ),
            )
            for r in (await db.execute(quote_query.order_by(CrmQuote.id.desc()).limit(20))).all()
        ]
    if type == "chat":
        from janus_api.whatsapp.models import Conversation

        chat_query = (
            select(
                Conversation.id,
                Contact.name,
                Contact.phone_e164,
                Contact.email,
                Conversation.status,
            )
            .join(Contact, Contact.id == Conversation.contact_id)
            .where(Conversation.tenant_id == tenant_id)
        )
        if term:
            chat_query = chat_query.where(
                or_(
                    text_like(Contact.name, like),
                    Contact.phone_e164.ilike(phone_like(term)) if searchable("phone") else false(),
                    Contact.email.ilike(like) if searchable("email") else false(),
                )
            )
        return [
            schemas.RecordOption(
                id=str(r.id),
                label=scrub_text(contact_label(r.name, r.phone_e164, r.email, "Customer"), hidden),
                detail=" · ".join(
                    x
                    for x in (
                        (r.phone_e164 if searchable("phone") else None)
                        or (r.email if searchable("email") else None),
                        r.status,
                    )
                    if x
                ),
            )
            for r in (await db.execute(chat_query.order_by(Conversation.id.desc()).limit(20))).all()
        ]
    if type == "ticket":
        from janus_api.support.models import SupportTicket

        ticket_query = select(
            SupportTicket.id, SupportTicket.number, SupportTicket.subject, SupportTicket.status
        ).where(SupportTicket.tenant_id == tenant_id)
        if term:
            ticket_query = ticket_query.where(
                or_(SupportTicket.number.ilike(like), SupportTicket.subject.ilike(like))
            )
        return [
            schemas.RecordOption(id=str(r.id), label=f"{r.number} · {r.subject}", detail=r.status)
            for r in (
                await db.execute(ticket_query.order_by(SupportTicket.id.desc()).limit(20))
            ).all()
        ]
    if type == "spend":
        from janus_api.finance.models import FinanceFundRequest

        spend_query = select(
            FinanceFundRequest.id,
            FinanceFundRequest.number,
            FinanceFundRequest.purpose,
            FinanceFundRequest.amount_paise,
        ).where(FinanceFundRequest.tenant_id == tenant_id)
        if term:
            spend_query = spend_query.where(
                or_(FinanceFundRequest.number.ilike(like), FinanceFundRequest.purpose.ilike(like))
            )
        return [
            schemas.RecordOption(
                id=str(r.id),
                label=f"{r.number} · {r.purpose}",
                detail=engine.rupees(r.amount_paise / 100),
            )
            for r in (
                await db.execute(spend_query.order_by(FinanceFundRequest.id.desc()).limit(20))
            ).all()
        ]
    from janus_api.finance.models import FinanceCreditNote

    note_query = select(
        FinanceCreditNote.id, FinanceCreditNote.number, FinanceCreditNote.reason
    ).where(FinanceCreditNote.tenant_id == tenant_id)
    if term:
        note_query = note_query.where(FinanceCreditNote.number.ilike(like))
    return [
        schemas.RecordOption(id=str(r.id), label=r.number, detail=r.reason)
        for r in (
            await db.execute(note_query.order_by(FinanceCreditNote.id.desc()).limit(20))
        ).all()
    ]


# --- Folders ------------------------------------------------------------------------------------


async def _folder(db: Db, tenant_id: int, folder_id: int) -> AutomationFolder:
    folder = await db.scalar(
        select(AutomationFolder).where(
            AutomationFolder.id == folder_id, AutomationFolder.tenant_id == tenant_id
        )
    )
    if folder is None:
        raise ApiError("folder_not_found", "That folder no longer exists.", 404)
    return folder


@router.get("/business/automation-folders", response_model=list[schemas.FolderOut])
async def automation_folders(actor: Automations, db: Db) -> list[schemas.FolderOut]:
    rows = await db.execute(
        select(AutomationFolder, func.count(AutomationWorkflow.id))
        .outerjoin(
            AutomationWorkflow,
            (AutomationWorkflow.folder_id == AutomationFolder.id)
            & (AutomationWorkflow.status != "archived"),
        )
        .where(AutomationFolder.tenant_id == actor.session.tenant_id)
        .group_by(AutomationFolder.id)
        .order_by(AutomationFolder.name)
    )
    return [
        schemas.FolderOut(id=str(folder.id), name=folder.name, count=count)
        for folder, count in rows.all()
    ]


@router.post("/business/automation-folders", response_model=schemas.FolderOut, status_code=201)
async def create_automation_folder(
    data: schemas.FolderIn, actor: Automations, db: Db
) -> schemas.FolderOut:
    taken = await db.scalar(
        select(AutomationFolder.id).where(
            AutomationFolder.tenant_id == actor.session.tenant_id,
            func.lower(AutomationFolder.name) == data.name.lower(),
        )
    )
    if taken is not None:
        raise ApiError("folder_exists", "A folder with that name already exists.", 409)
    folder = AutomationFolder(tenant_id=actor.session.tenant_id, name=data.name)
    db.add(folder)
    await db.flush()
    return schemas.FolderOut(id=str(folder.id), name=folder.name, count=0)


@router.delete("/business/automation-folders/{folder_id}", status_code=204)
async def delete_automation_folder(folder_id: int, actor: Automations, db: Db) -> Response:
    folder = await _folder(db, actor.session.tenant_id, folder_id)
    # Its workflows stay, unfiled.
    await db.execute(
        update(AutomationWorkflow)
        .where(
            AutomationWorkflow.tenant_id == actor.session.tenant_id,
            AutomationWorkflow.folder_id == folder.id,
        )
        .values(folder_id=None)
    )
    await db.delete(folder)
    await db.flush()
    return Response(status_code=204)


@router.post("/business/automations/{workflow_id}/folder", response_model=schemas.WorkflowOut)
async def move_automation(
    workflow_id: int, data: schemas.MoveToFolder, actor: Automations, db: Db
) -> schemas.WorkflowOut:
    item = await _workflow(db, actor, workflow_id, lock=True)
    if data.folderId is not None:
        await _folder(db, actor.session.tenant_id, data.folderId)
    item.folder_id = data.folderId
    return await workflow_out(db, item)


# --- Workflows ----------------------------------------------------------------------------------


@router.get("/business/automations", response_model=list[schemas.WorkflowOut])
async def automations(
    actor: Automations, db: Db, module: Annotated[str | None, Query(max_length=40)] = None
) -> list[schemas.WorkflowOut]:
    """The company's workflows. With `module` (a workspace's kind, such as crm_sales), only that
    workspace's: those made in it, and older ones made nowhere in particular whose trigger or
    steps belong to it. Business Management, without `module`, sees them all."""
    items = list(
        (
            await db.scalars(
                select(AutomationWorkflow)
                .where(
                    AutomationWorkflow.tenant_id == actor.session.tenant_id,
                    await _visible(db, actor),
                    AutomationWorkflow.status != "archived",
                )
                .order_by(AutomationWorkflow.id)
            )
        ).all()
    )
    if module:
        kinds = await _workspace_kinds(db, actor.session.tenant_id)
        items = [
            i
            for i in items
            if (kinds.get(i.workspace_id) == module)
            or (i.workspace_id is None and module in modules_of(i.trigger or {}, i.actions or []))
        ]
    return await workflows_out(db, items)


async def _workspace_kinds(db: Db, tenant_id: int) -> dict[int | None, str]:
    rows = await db.execute(
        select(BusinessWorkspace.id, BusinessWorkspace.workspace_type).where(
            BusinessWorkspace.tenant_id == tenant_id
        )
    )
    return {int(r[0]): str(r[1]) for r in rows.all()}


@router.post("/business/automations", response_model=schemas.WorkflowOut, status_code=201)
async def create_automation(
    data: schemas.WorkflowCreate, actor: Automations, db: Db, request: Request
) -> schemas.WorkflowOut:
    if data.workspaceId is None and data.workspace:
        kinds = await _workspace_kinds(db, actor.session.tenant_id)
        data.workspaceId = next((k for k, v in kinds.items() if v == data.workspace), None)
    await service.ensure_workspace_access(
        db, actor.session.tenant_id, actor.user.id, data.workspaceId
    )
    if data.folderId is not None:
        await _folder(db, actor.session.tenant_id, data.folderId)
    await _check_owner(db, actor.session.tenant_id, data.ownerId)
    _check_trigger(actor, data.trigger)
    taken = await db.scalar(
        select(AutomationWorkflow.id).where(
            AutomationWorkflow.tenant_id == actor.session.tenant_id,
            AutomationWorkflow.name == data.name,
        )
    )
    if taken is not None:
        raise ApiError(
            "name_taken", "A workflow with that name already exists. Choose another name.", 409
        )
    item = AutomationWorkflow(
        tenant_id=actor.session.tenant_id,
        workspace_id=data.workspaceId,
        folder_id=data.folderId,
        name=data.name,
        description=data.description,
        trigger=data.trigger,
        actions=data.actions,
        requires_approval=data.requiresApproval,
        created_by=actor.user.id,
        owner_id=data.ownerId or actor.user.id,
    )
    db.add(item)
    await db.flush()
    record(
        db,
        "business.automation_created",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": item.id},
    )
    return await workflow_out(db, item)


def _run_filters[Q: Select[Any]](
    query: Q,
    status: str | None,
    since: date | None,
    until: date | None,
    record_type: str | None,
    record_id: int | None,
    before: int | None,
) -> Q:
    if status == "failed":
        query = query.where(AutomationExecution.status.in_(FAILED))
    elif status == "waiting":
        query = query.where(AutomationExecution.status.in_((*WAITING, "queued", "approved")))
    elif status:
        query = query.where(AutomationExecution.status == status)
    if since is not None:
        query = query.where(
            AutomationExecution.created_at
            >= datetime.combine(since, datetime.min.time(), engine.IST)
        )
    if until is not None:
        query = query.where(
            AutomationExecution.created_at
            < datetime.combine(until + timedelta(days=1), datetime.min.time(), engine.IST)
        )
    if record_type and record_id is not None:
        key = engine.RECORD_KEYS.get(record_type)
        if key is None:
            raise ApiError("invalid_record", "Unknown record type.", 422)
        query = query.where(AutomationExecution.event[key].astext == str(record_id))
    if before is not None:
        query = query.where(AutomationExecution.id < before)
    return query


RunFilter = Annotated[
    str | None,
    Query(pattern="^(completed|failed|waiting|pending_approval|cancelled|rejected|queued)$"),
]


@router.get("/business/automations/executions", response_model=list[schemas.ExecutionOut])
async def executions_for_business(
    actor: RunReaders,
    db: Db,
    status: RunFilter = None,
    since: Annotated[date | None, Query(alias="from")] = None,
    until: Annotated[date | None, Query(alias="to")] = None,
    before: int | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[schemas.ExecutionOut]:
    """The latest runs across the workflows the person can see; `before` pages back by id."""
    query = (
        select(AutomationExecution, AutomationWorkflow.name)
        .join(AutomationWorkflow, AutomationWorkflow.id == AutomationExecution.workflow_id)
        .where(
            AutomationExecution.tenant_id == actor.session.tenant_id,
            await _visible(db, actor),
            AutomationExecution.status.not_in(NOT_RUNS),
        )
    )
    if "automations:manage" not in actor.permissions:
        # Approvers see what waits for them, not every run's details.
        query = query.where(AutomationExecution.status == "pending_approval")
    query = _run_filters(query, status, since, until, None, None, before)
    rows = await db.execute(query.order_by(AutomationExecution.id.desc()).limit(limit))
    return [execution_out(item, name) for item, name in rows.all()]


@router.get("/business/automations/{workflow_id}/runs", response_model=list[schemas.ExecutionOut])
async def workflow_runs(
    workflow_id: int,
    actor: Automations,
    db: Db,
    status: RunFilter = None,
    since: Annotated[date | None, Query(alias="from")] = None,
    until: Annotated[date | None, Query(alias="to")] = None,
    recordType: Annotated[schemas.RecordType | None, Query()] = None,
    recordId: int | None = None,
    before: int | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[schemas.ExecutionOut]:
    """One workflow's runs, newest first, with filters; `before` pages back by id."""
    workflow = await _workflow(db, actor, workflow_id)
    query = select(AutomationExecution).where(
        AutomationExecution.tenant_id == actor.session.tenant_id,
        AutomationExecution.workflow_id == workflow.id,
        AutomationExecution.status.not_in(NOT_RUNS),
    )
    query = _run_filters(query, status, since, until, recordType, recordId, before)
    items = (await db.scalars(query.order_by(AutomationExecution.id.desc()).limit(limit))).all()
    return [execution_out(item) for item in items]


@router.get("/business/automations/{workflow_id}/versions", response_model=list[schemas.VersionOut])
async def workflow_versions(
    workflow_id: int, actor: Automations, db: Db
) -> list[schemas.VersionOut]:
    workflow = await _workflow(db, actor, workflow_id)
    rows = (
        await db.scalars(
            select(AutomationWorkflowVersion)
            .where(AutomationWorkflowVersion.workflow_id == workflow.id)
            .order_by(AutomationWorkflowVersion.version.desc())
        )
    ).all()
    names = await _names(db, {r.run_as_user_id for r in rows} | {r.published_by for r in rows})
    return [
        schemas.VersionOut(
            version=row.version,
            trigger=row.trigger,
            actions=row.actions,
            requiresApproval=row.requires_approval,
            runAs={"id": str(row.run_as_user_id), "name": names.get(row.run_as_user_id, "")},
            publishedBy={"id": str(row.published_by), "name": names.get(row.published_by, "")},
            publishedAt=row.published_at,
            changeNote=row.change_note,
            live=row.version == workflow.live_version,
            steps=sum(1 for _ in engine.walk(row.actions or [], skip_disabled=False)),
        )
        for row in rows
    ]


@router.post(
    "/business/automations/{workflow_id}/versions/{version}/restore",
    response_model=schemas.WorkflowOut,
)
async def restore_version(
    workflow_id: int, version: int, actor: Automations, db: Db, request: Request
) -> schemas.WorkflowOut:
    """Copy a published version into the draft. The live version is not changed until publish."""
    item = await _workflow(db, actor, workflow_id, lock=True)
    row = await db.scalar(
        select(AutomationWorkflowVersion).where(
            AutomationWorkflowVersion.workflow_id == item.id,
            AutomationWorkflowVersion.version == version,
        )
    )
    if row is None:
        raise ApiError("not_found", "That version does not exist.", 404)
    item.trigger, item.actions = dict(row.trigger or {}), list(row.actions or [])
    item.requires_approval = row.requires_approval
    record(
        db,
        "business.automation_version_restored",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": item.id, "version": version},
    )
    return await workflow_out(db, item)


@router.patch("/business/automations/{workflow_id}/draft", response_model=schemas.WorkflowOut)
async def save_workflow_draft(
    workflow_id: int, data: schemas.WorkflowUpdate, actor: Automations, db: Db, request: Request
) -> schemas.WorkflowOut:
    """Save the draft. Never changes whether the workflow is on, or what its live version runs."""
    item = await _workflow(db, actor, workflow_id, lock=True)
    if data.name is not None and data.name != item.name:
        taken = await db.scalar(
            select(AutomationWorkflow.id).where(
                AutomationWorkflow.tenant_id == item.tenant_id,
                AutomationWorkflow.name == data.name,
                AutomationWorkflow.id != item.id,
            )
        )
        if taken is not None:
            raise ApiError("name_taken", "Another workflow already has that name.", 409)
    if data.ownerId is not None:
        await _check_owner(db, actor.session.tenant_id, data.ownerId)
        item.owner_id = data.ownerId
    _apply_draft(item, data)
    _check_trigger(actor, item.trigger)
    record(
        db,
        "business.automation_draft_saved",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": workflow_id},
    )
    return await workflow_out(db, item)


@router.post("/business/automations/{workflow_id}/publish", response_model=schemas.WorkflowOut)
async def publish_workflow(
    workflow_id: int, payload: schemas.PublishPayload, actor: Automations, db: Db, request: Request
) -> schemas.WorkflowOut:
    """Publish the draft as the next version and switch it on. It must be ready, and the publisher
    (whom runs act as) must be able to do every step."""
    item = await _workflow(db, actor, workflow_id, lock=True)
    await _publish(db, actor, item, payload.changeNote, request_ip(request))
    return await workflow_out(db, item)


@router.post("/business/automations/{workflow_id}/test")
async def test_workflow(
    workflow_id: int, payload: schemas.TestPayload, actor: Automations, db: Db, request: Request
) -> dict[str, Any]:
    """Run the draft on a real record, as the person testing, and keep nothing: every change is
    rolled back, and no customer is messaged. Says what each step would do."""
    item = await _workflow(db, actor, workflow_id)
    trigger = dict(item.trigger or {})
    record_type = engine.TRIGGERS.get(str(trigger.get("type") or ""), {}).get("record")
    event: dict[str, Any] = {"trigger": "test"}
    if trigger.get("type") == "schedule":
        # A scheduled summary is tested with the figures as they are now.
        event["summary"] = True
    if record_type:
        if payload.recordType != record_type or payload.recordId is None:
            raise ApiError(
                "record_required",
                f"Choose the {engine.RECORD_WORDS[record_type]} to test this workflow on.",
                422,
            )
        event[engine.RECORD_KEYS[record_type]] = payload.recordId
        if record_type == "chat":
            from janus_api.whatsapp.models import Conversation

            lead_id = await db.scalar(
                select(Conversation.lead_id).where(
                    Conversation.tenant_id == item.tenant_id, Conversation.id == payload.recordId
                )
            )
            if lead_id:
                event["lead_id"] = int(lead_id)
    who = engine.Runner(actor.user.id, set(actor.permissions), actor.user.name)
    if not await engine.in_reach(db, actor.session.tenant_id, who, event):
        raise ApiError("not_found", "Record not found.", 404)
    if record_type:
        try:
            await engine.load_record(db, actor.session.tenant_id, event)
        except engine.StepError as error:
            if error.code == "record_missing":
                raise ApiError("not_found", "Record not found.", 404) from error
    outcome = await engine.test_run(db, item, event, who, try_ai=payload.tryAi)
    record(
        db,
        "business.automation_tested",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={
            "workflow_id": item.id,
            "record_type": payload.recordType or "",
            "record_id": payload.recordId or 0,
            "status": str(outcome["status"]),
            "try_ai": payload.tryAi,
        },
    )
    return outcome


@router.post("/business/automations/{workflow_id}/on", response_model=schemas.WorkflowOut)
@router.post("/business/automations/{workflow_id}/off", response_model=schemas.WorkflowOut)
async def set_workflow_status(
    workflow_id: int, actor: Automations, db: Db, request: Request
) -> schemas.WorkflowOut:
    """On: switch the live version back on, or publish the draft as version 1 when there is none.
    Off: stop starting new runs; runs already started carry on."""
    item = await _workflow(db, actor, workflow_id, lock=True)
    if request.url.path.endswith("/on"):
        if item.live_version is None:
            await _publish(db, actor, item, "Switched on", request_ip(request))
        elif item.run_as_user_id not in (None, actor.user.id):
            # Runs never borrow someone else's reach: switching on a workflow published by
            # someone else makes the switcher the person its runs act as, on the same steps.
            await _restamp(db, actor, item, request_ip(request))
        else:
            item.status, item.failure_streak, item.paused_reason = "active", 0, None
    else:
        item.status = "paused"
        item.paused_reason = None
    record(
        db,
        "business.automation_switched",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": item.id, "status": item.status},
    )
    return await workflow_out(db, item)


@router.get("/business/automations/{workflow_id}/webhook-secret")
async def webhook_secret(
    workflow_id: int,
    actor: Automations,
    db: Db,
    request: Request,
    generation: Annotated[int, Query(ge=1, le=1000)] = 1,
) -> dict[str, str]:
    """The secret a Call a webhook step signs with, for the receiving app to check signatures.
    Shown only to people who manage automations, and every showing is recorded."""
    from janus_api.business import webhooks

    item = await _workflow(db, actor, workflow_id)
    record(
        db,
        "business.automation_webhook_secret_shown",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": item.id, "generation": generation},
    )
    return {
        "secret": webhooks.signing_secret(item.tenant_id, item.id, generation),
        "header": "X-Janus-Signature",
        "signs": "HMAC-SHA256 of the X-Janus-Timestamp value, a dot, and the request body",
    }


@router.get("/business/automations/{workflow_id}", response_model=schemas.WorkflowOut)
async def automation_detail(workflow_id: int, actor: Automations, db: Db) -> schemas.WorkflowOut:
    return await workflow_out(db, await _workflow(db, actor, workflow_id))


@router.post(
    "/business/automations/{workflow_id}/run", response_model=schemas.ExecutionOut, status_code=202
)
async def run_automation(
    workflow_id: int, actor: Automations, db: Db, request: Request
) -> schemas.ExecutionOut:
    """Start a run of the live version by hand, acting as the person who starts it."""
    workflow = await _workflow(db, actor, workflow_id)
    if workflow.live_version is None:
        raise ApiError(
            "not_published", "Publish this workflow before running it. To try it, test it.", 422
        )
    version = await db.scalar(
        select(AutomationWorkflowVersion).where(
            AutomationWorkflowVersion.workflow_id == workflow.id,
            AutomationWorkflowVersion.version == workflow.live_version,
        )
    )
    assert version is not None
    if engine.TRIGGERS.get(str((version.trigger or {}).get("type") or ""), {}).get("record"):
        raise ApiError(
            "starts_from_record",
            "This workflow starts from a record, so it runs by itself. Test it on a record.",
            422,
        )
    _refuse_unsupported(version.actions or [])
    item = AutomationExecution(
        tenant_id=actor.session.tenant_id,
        workflow_id=workflow.id,
        version=version.version,
        status="pending_approval" if version.requires_approval else "queued",
        event={
            "trigger": "manual",
            "requested_by": actor.user.id,
            # Run now on a scheduled summary: its figures as they are now.
            **({"summary": True} if (version.trigger or {}).get("type") == "schedule" else {}),
        },
        result={},
    )
    db.add(item)
    await db.flush()
    if item.status == "pending_approval":
        await engine.ask_approvers(db, item, workflow)
    record(
        db,
        "business.automation_run_requested",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": workflow.id, "execution_id": item.id},
    )
    await db.refresh(item)
    return execution_out(item)


async def _execution(
    db: Db, actor: Actor, execution_id: int
) -> tuple[AutomationExecution, AutomationWorkflow]:
    item = await db.scalar(
        select(AutomationExecution)
        .where(
            AutomationExecution.id == execution_id,
            AutomationExecution.tenant_id == actor.session.tenant_id,
        )
        .with_for_update()
    )
    if item is None or item.status in NOT_RUNS:
        raise ApiError("not_found", "Run not found.", 404)
    workflow = await db.scalar(
        select(AutomationWorkflow).where(AutomationWorkflow.id == item.workflow_id)
    )
    if workflow is None:
        raise ApiError("not_found", "Workflow not found.", 404)
    await service.ensure_workspace_access(
        db, actor.session.tenant_id, actor.user.id, workflow.workspace_id
    )
    return item, workflow


@router.post(
    "/business/automations/executions/{execution_id}/approve", response_model=schemas.ExecutionOut
)
async def approve_execution(
    execution_id: int, actor: Approvers, db: Db, request: Request
) -> schemas.ExecutionOut:
    item, _ = await _execution(db, actor, execution_id)
    if item.status != "pending_approval":
        raise ApiError("not_waiting", "This run is not waiting for an approval.", 409)
    item.status = "approved"
    item.approved_by = actor.user.id
    record(
        db,
        "business.automation_approved",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"execution_id": item.id},
    )
    return execution_out(item)


@router.post(
    "/business/automations/executions/{execution_id}/reject", response_model=schemas.ExecutionOut
)
async def reject_execution(
    execution_id: int, payload: schemas.RejectPayload, actor: Approvers, db: Db, request: Request
) -> schemas.ExecutionOut:
    """Turn down a run waiting for approval: nothing after the approval happens."""
    item, _ = await _execution(db, actor, execution_id)
    if item.status != "pending_approval":
        raise ApiError("not_waiting", "This run is not waiting for an approval.", 409)
    result = dict(item.result or {})
    steps = list(result.get("steps", []))
    if steps and steps[-1].get("status") == "waiting":
        steps[-1] = {
            **steps[-1],
            "status": "rejected",
            "detail": f"Turned down by {actor.user.name}",
        }
    reason = payload.reason.strip()
    result.update(
        steps=steps,
        rejected_by=actor.user.name,
        error={
            "code": "rejected",
            "message": f"Turned down by {actor.user.name}" + (f": {reason}" if reason else "."),
        },
    )
    item.result, item.status, item.completed_at = result, "rejected", now()
    record(
        db,
        "business.automation_rejected",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"execution_id": item.id, "reason": reason},
    )
    return execution_out(item)


@router.post(
    "/business/automations/executions/{execution_id}/cancel", response_model=schemas.ExecutionOut
)
async def cancel_execution(
    execution_id: int, actor: Automations, db: Db, request: Request
) -> schemas.ExecutionOut:
    """Stop a run that has not finished (queued, waiting, or waiting for approval). Steps already
    done stay done."""
    item, _ = await _execution(db, actor, execution_id)
    if item.status not in ("queued", "approved", *WAITING):
        raise ApiError("not_running", "Only a run that has not finished can be cancelled.", 409)
    result = dict(item.result or {})
    steps = list(result.get("steps", []))
    if steps and steps[-1].get("status") == "waiting":
        steps[-1] = {
            **steps[-1],
            "status": "cancelled",
            "detail": f"Cancelled by {actor.user.name}",
        }
    result.update(steps=steps, cancelled_by=actor.user.name)
    item.result, item.status, item.completed_at, item.wake_at = result, "cancelled", now(), None
    record(
        db,
        "business.automation_cancelled",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"execution_id": item.id},
    )
    return execution_out(item)


@router.post(
    "/business/automations/executions/{execution_id}/retry", response_model=schemas.ExecutionOut
)
async def retry_execution(
    execution_id: int, actor: Automations, db: Db, request: Request
) -> schemas.ExecutionOut:
    """Carry a failed run on from the step that failed, on the same version. Steps already done
    are not repeated."""
    item, workflow = await _execution(db, actor, execution_id)
    if item.status != "failed":
        raise ApiError("not_failed", "Only a failed run can be retried.", 409)
    if workflow.status == "archived":
        raise ApiError("workflow_archived", "This workflow was archived.", 409)
    result = dict(item.result or {})
    steps = list(result.get("steps", []))
    if steps and steps[-1].get("status") == "failed":
        steps[-1] = {**steps[-1], "status": "retried"}
    result.pop("error", None)
    result.pop("broken_tries", None)
    result.update(
        steps=steps, retries=int(result.get("retries", 0)) + 1, retried_by=actor.user.name
    )
    if "cursor" not in result and "next_index" not in result:
        result["cursor"] = [0]
    item.result, item.status, item.completed_at = result, "queued", None
    record(
        db,
        "business.automation_retried",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"execution_id": item.id},
    )
    return execution_out(item)


@router.patch("/business/automations/{workflow_id}", response_model=schemas.WorkflowOut)
async def update_automation(
    workflow_id: int, data: schemas.WorkflowUpdate, actor: Automations, db: Db, request: Request
) -> schemas.WorkflowOut:
    """Change the draft (and, with `status`, switch it on or off as /on and /off do)."""
    item = await _workflow(db, actor, workflow_id, lock=True)
    if data.ownerId is not None:
        await _check_owner(db, actor.session.tenant_id, data.ownerId)
        item.owner_id = data.ownerId
    _apply_draft(item, data)
    _check_trigger(actor, item.trigger)
    if data.status == "active":
        if item.live_version is None:
            await _publish(db, actor, item, "Switched on", request_ip(request))
        else:
            item.status, item.failure_streak, item.paused_reason = "active", 0, None
    elif data.status in ("paused", "draft"):
        item.status = "paused" if item.live_version is not None else "draft"
    record(
        db,
        "business.automation_updated",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": item.id},
    )
    return await workflow_out(db, item)


@router.delete("/business/automations/{workflow_id}", response_model=schemas.WorkflowOut)
async def archive_automation(
    workflow_id: int, actor: Automations, db: Db, request: Request
) -> schemas.WorkflowOut:
    """Archive: it stops, its runs that have not finished are cancelled, history is kept."""
    item = await _workflow(db, actor, workflow_id, lock=True)
    item.status = "archived"
    await db.execute(
        update(AutomationExecution)
        .where(
            AutomationExecution.tenant_id == item.tenant_id,
            AutomationExecution.workflow_id == item.id,
            AutomationExecution.status.in_(("queued", "approved", *WAITING)),
        )
        .values(status="cancelled", completed_at=now(), wake_at=None)
    )
    record(
        db,
        "business.automation_archived",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": workflow_id},
    )
    return await workflow_out(db, item)
