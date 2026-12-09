"""A sandbox company never sends anything to customers or outside systems.

Every place that sends email or WhatsApp to a customer, emails a team member from a workflow, or
calls a webhook asks is_sandbox() first and stops with NOT_SENT instead.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.backup.models import DataJob, Sandbox

NOT_SENT = "Not sent: this is a sandbox company, and nothing is sent from a sandbox."
CODE = "sandbox_no_send"


async def is_sandbox(db: AsyncSession, tenant_id: int) -> bool:
    """True for a sandbox company, including one that was deleted (it stays silent for good)."""
    return await db.scalar(select(Sandbox.id).where(Sandbox.tenant_id == tenant_id)) is not None


async def is_restored_copy(db: AsyncSession, tenant_id: int) -> bool:
    """True for a company made by restoring a backup "into a new company". Read under its own
    context (the restore job is seen from the company it wrote into)."""
    found = await db.scalar(
        select(DataJob.id)
        .where(DataJob.kind == "restore_new", DataJob.target_tenant_id == tenant_id)
        .limit(1)
    )
    return found is not None
