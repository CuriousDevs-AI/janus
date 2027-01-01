"""The next number of a finance series whose records can be removed."""

from sqlalchemy import BigInteger, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.finance.models import FinanceBill, FinanceDebitNote, FinanceInvoice


async def next_in_series(
    db: AsyncSession,
    tenant_id: int,
    model: type[FinanceBill] | type[FinanceDebitNote] | type[FinanceInvoice],
    series: str,
    first: int,
) -> int:
    """One above the highest number used in `series` ("BILL" of BILL-2026-0101), over all years.
    Not a count: that goes down when an opening balance is removed, onto a number in use."""
    highest = await db.scalar(
        select(func.max(cast(func.substring(model.number, r"\d+$"), BigInteger))).where(
            model.tenant_id == tenant_id, model.number.like(f"{series}-%")
        )
    )
    return max(first, (highest or 0) + 1)
