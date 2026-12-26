"""Numbers a company gives its documents, one after the other (INV-2026-0101, BILL-2026-0102)."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def one_at_a_time(db: AsyncSession, tenant_id: int, document: str) -> None:
    """Waits until no one else in the company is adding this kind of document, then holds the place
    until the transaction ends. Taken before the number is read, two added at once never take the
    same one; taken before the check for a replay, the same request sent twice at once finds the
    first one's document."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"{document}-number:{tenant_id}"},
    )
