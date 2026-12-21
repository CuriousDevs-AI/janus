"""What Business Management tells other modules about one company. Other modules read it through
these functions, never its tables. Each runs under the company's own context, so row-level
security applies."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from janus_api.business import access, service
from janus_api.business.models import AutomationExecution, AutomationWorkflow, BusinessWorkspace

# A run that did not do its work: it failed, or a step was refused. Test runs have their own
# statuses, so they are never among these.
FAILED = ("failed", "refused")
# Where workflow runs waiting for approval are decided, and the permission their approve route asks.
BUSINESS = "business"
RUN_APPROVERS = "approvals:manage"


@dataclass(frozen=True)
class FailedRuns:
    """One workflow's failed runs over a span: how many, and why the latest one failed."""

    workflow_id: int
    name: str
    count: int
    reason: str


async def decided_by(db: AsyncSession, tenant_id: int, user_id: int) -> frozenset[str]:
    """The workspaces (by type) whose requests this person decides: their permissions pass that
    workspace's approve routes, which ask for the permission of its leads (access.LEADS). With
    "business" when they approve workflow runs. Never HR: there it is decided request by request
    (hr.overview.pending_approvals). Nor a workspace the Owner switched off, whose routes refuse
    every decision until it is on again."""
    held = await service._permissions(db, tenant_id, user_id)
    off = await switched_off(db, tenant_id)
    decides = {
        kind
        for kind in access.LEADS
        if kind != "hr_people" and kind not in off and access.leads(kind, held)
    }
    if RUN_APPROVERS in held:
        decides.add(BUSINESS)
    return frozenset(decides)


async def switched_off(db: AsyncSession, tenant_id: int) -> frozenset[str]:
    """The workspaces (by type) the Owner created and then switched off (access.switched_off)."""
    rows = await db.scalars(
        select(BusinessWorkspace.workspace_type).where(
            BusinessWorkspace.tenant_id == tenant_id, BusinessWorkspace.status != "active"
        )
    )
    return frozenset(rows.all())


async def pending_workflow_runs(db: AsyncSession, tenant_id: int, user_id: int) -> int:
    """Workflow runs waiting for approval, of the workflows this person sees (an approver opens
    only those, as on the Workflows page)."""
    count = await db.scalar(
        select(func.count(AutomationExecution.id))
        .join(AutomationWorkflow, AutomationWorkflow.id == AutomationExecution.workflow_id)
        .where(
            AutomationExecution.tenant_id == tenant_id,
            AutomationExecution.status == "pending_approval",
            await seen_by(db, tenant_id, user_id),
        )
    )
    return int(count or 0)


async def seen_by(db: AsyncSession, tenant_id: int, user_id: int) -> ColumnElement[bool]:
    """The workflows a person sees on the Workflows page: those made in no workspace in
    particular, and those of the switched-on workspaces their permissions open."""
    workspace_ids = await service.accessible_workspace_ids(db, tenant_id, user_id)
    return or_(
        AutomationWorkflow.workspace_id.is_(None),
        AutomationWorkflow.workspace_id.in_(workspace_ids),
    )


async def failed_runs(
    db: AsyncSession, tenant_id: int, user_id: int, since: datetime
) -> list[FailedRuns]:
    """Runs that failed since then, by workflow, the most first, counted in the database. Only
    the workflows this person sees: a run's name and error can name records and people."""
    rows = (
        await db.execute(
            select(
                AutomationExecution.workflow_id,
                AutomationWorkflow.name,
                func.count(AutomationExecution.id),
                func.max(AutomationExecution.id),
            )
            .join(AutomationWorkflow, AutomationWorkflow.id == AutomationExecution.workflow_id)
            .where(
                AutomationExecution.tenant_id == tenant_id,
                AutomationExecution.status.in_(FAILED),
                AutomationExecution.created_at >= since,
                await seen_by(db, tenant_id, user_id),
            )
            .group_by(AutomationExecution.workflow_id, AutomationWorkflow.name)
            .order_by(func.count(AutomationExecution.id).desc(), AutomationWorkflow.name)
            .limit(20)
        )
    ).all()
    reasons: dict[int, str] = {}
    if rows:
        latest = await db.execute(
            select(AutomationExecution.id, AutomationExecution.result["error"]).where(
                AutomationExecution.id.in_([int(row[3]) for row in rows])
            )
        )
        for run_id, error in latest:
            reasons[int(run_id)] = (
                str(error.get("message") or "") if isinstance(error, dict) else ""
            )
    return [
        FailedRuns(
            workflow_id=int(workflow_id),
            name=str(name),
            count=int(count),
            reason=reasons.get(int(last), ""),
        )
        for workflow_id, name, count, last in rows
    ]
