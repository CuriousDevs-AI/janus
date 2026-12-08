"""What Business Management tells other modules about one company. Other modules read it through
these functions, never its tables. Each runs under the company's own context, so row-level
security applies."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.business.models import AutomationExecution, AutomationWorkflow

# A run that did not do its work: it failed, or a step was refused. Test runs have their own
# statuses, so they are never among these.
FAILED = ("failed", "refused")


@dataclass(frozen=True)
class FailedRuns:
    """One workflow's failed runs over a span: how many, and why the latest one failed."""

    workflow_id: int
    name: str
    count: int
    reason: str


async def pending_workflow_runs(db: AsyncSession, tenant_id: int) -> int:
    """Workflow runs waiting for someone to approve them."""
    count = await db.scalar(
        select(func.count(AutomationExecution.id)).where(
            AutomationExecution.tenant_id == tenant_id,
            AutomationExecution.status == "pending_approval",
        )
    )
    return int(count or 0)


async def failed_runs(db: AsyncSession, tenant_id: int, since: datetime) -> list[FailedRuns]:
    """Runs that failed since then, by workflow, the most first, counted in the database."""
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
