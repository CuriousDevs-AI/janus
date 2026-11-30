"""A sandbox company never sends anything to customers or outside systems.

Every place that sends email or WhatsApp to a customer, emails a team member from a workflow, or
calls a webhook asks is_sandbox() first and stops with NOT_SENT instead.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.backup.models import Sandbox

NOT_SENT = "Not sent: this is a sandbox company, and nothing is sent from a sandbox."
CODE = "sandbox_no_send"


async def is_sandbox(db: AsyncSession, tenant_id: int) -> bool:
    """True for a sandbox company, including one that was deleted (it stays silent for good)."""
    return await db.scalar(select(Sandbox.id).where(Sandbox.tenant_id == tenant_id)) is not None
