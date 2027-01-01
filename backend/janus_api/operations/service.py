"""What other modules may ask Operations: its purchase orders, the goods received on them,
and its items' HSN codes."""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.operations.models import OpsItem, OpsPoLine, OpsPurchaseOrder


@dataclass(frozen=True)
class ReceivedOrder:
    number: str
    received_paise: int


async def received_order(db: AsyncSession, tenant_id: int, po_key: str) -> ReceivedOrder | None:
    """A purchase order's number and the value of the goods received on it, or None if missing."""
    order = await db.scalar(
        select(OpsPurchaseOrder).where(
            OpsPurchaseOrder.tenant_id == tenant_id, OpsPurchaseOrder.po_key == po_key
        )
    )
    if order is None:
        return None
    lines = (await db.scalars(select(OpsPoLine).where(OpsPoLine.po_id == order.id))).all()
    received = sum(
        int((line.received_qty * line.rate_paise).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        for line in lines
    )
    return ReceivedOrder(number=order.number, received_paise=received)


@dataclass(frozen=True)
class OrderLine:
    qty: Decimal
    received: Decimal
    # Paise for one.
    rate: int


@dataclass(frozen=True)
class Order:
    key: str
    number: str
    vendor: str
    booked_on: date
    lines: list[OrderLine]


async def orders(db: AsyncSession, tenant_id: int) -> list[Order]:
    """Every purchase order, newest first, with what was ordered and received on each line."""
    rows = (
        await db.scalars(
            select(OpsPurchaseOrder)
            .where(OpsPurchaseOrder.tenant_id == tenant_id)
            .order_by(OpsPurchaseOrder.id.desc())
        )
    ).all()
    lines: dict[int, list[OrderLine]] = {}
    for line in await db.scalars(
        select(OpsPoLine)
        .where(OpsPoLine.tenant_id == tenant_id)
        .order_by(OpsPoLine.po_id, OpsPoLine.position)
    ):
        lines.setdefault(line.po_id, []).append(
            OrderLine(qty=line.qty, received=line.received_qty, rate=line.rate_paise)
        )
    return [
        Order(
            key=row.po_key,
            number=row.number,
            vendor=row.vendor,
            booked_on=row.booked_on,
            lines=lines.get(row.id, []),
        )
        for row in rows
    ]


async def item_codes(db: AsyncSession, tenant_id: int) -> list[tuple[str, str]]:
    """Each item's name and HSN code."""
    rows = await db.execute(
        select(OpsItem.name, OpsItem.hsn).where(OpsItem.tenant_id == tenant_id).order_by(OpsItem.id)
    )
    return [(name, hsn) for name, hsn in rows.all()]
