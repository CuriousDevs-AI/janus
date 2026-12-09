"""Clearing out refresh tokens that can no longer be used, for the worker.

Kept apart from auth.service so the worker can load it on its own: auth.service reaches billing,
which reaches back into auth.service while it is still loading.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# Retired tokens the worker deletes per pass, every ten minutes: far more than ten minutes retire.
PRUNE_BATCH = 5000


async def prune_retired_refreshes(factory: async_sessionmaker[AsyncSession]) -> int:
    """Deletes a batch of retired refresh tokens that can no longer be used: older than a session
    lasts, or of a session that expired or ended (migration 0563). Returns how many went."""
    async with factory() as db, db.begin():
        pruned = await db.scalar(
            text("SELECT public.prune_retired_refreshes(:batch)"), {"batch": PRUNE_BATCH}
        )
        return int(pruned or 0)
