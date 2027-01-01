"""What Operations tells other modules about one company: its stock, and the stock adjustments and
purchase requisitions waiting for a decision.

Other modules read Operations through these functions, never its tables. Each runs under the
company's own context (the caller sets it), so row-level security applies.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Row, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.operations.models import (
    OpsAdjustment,
    OpsBatch,
    OpsDispatch,
    OpsItem,
    OpsMovement,
    OpsRequisition,
    OpsTransfer,
)


@dataclass(frozen=True)
class Stock:
    items: int
    below_reorder: int
    expiring_batches: int
    dispatches_in_transit: int
    # Paise, valued at each item's rate: on hand in every location, batches included, and on the
    # road between two of them.
    stock_value: Decimal


async def _items(db: AsyncSession, tenant_id: int) -> Sequence[Row[Any]]:
    """Each item's reorder level, rate, stock on hand and quantity on the road."""
    on_hand = (
        select(OpsMovement.item_id, func.sum(OpsMovement.qty).label("qty"))
        .where(OpsMovement.tenant_id == tenant_id)
        .group_by(OpsMovement.item_id)
        .subquery()
    )
    # It left the sender's stock when sent and joins the receiver's when received.
    on_road = (
        select(OpsTransfer.item_id, func.sum(OpsTransfer.qty).label("qty"))
        .where(OpsTransfer.tenant_id == tenant_id, OpsTransfer.status == "in transit")
        .group_by(OpsTransfer.item_id)
        .subquery()
    )
    rows: Sequence[Row[Any]] = (
        await db.execute(
            select(
                OpsItem.reorder_level,
                OpsItem.rate_paise,
                func.coalesce(on_hand.c.qty, 0),
                func.coalesce(on_road.c.qty, 0),
            )
            .outerjoin(on_hand, on_hand.c.item_id == OpsItem.id)
            .outerjoin(on_road, on_road.c.item_id == OpsItem.id)
            .where(OpsItem.tenant_id == tenant_id)
        )
    ).all()
    return rows


def _value(items: Sequence[Row[Any]]) -> Decimal:
    return sum(
        (max(Decimal(0), Decimal(qty) + Decimal(road)) * rate for _, rate, qty, road in items),
        Decimal(0),
    )


async def stock_value(db: AsyncSession, tenant_id: int) -> Decimal:
    """What the company's stock is worth in paise, as on the Portfolio and in Operations."""
    return _value(await _items(db, tenant_id))


async def stock(db: AsyncSession, tenant_id: int, today: date) -> Stock:
    """Stock on hand is the sum of movements; an item is low when that sum is at or under its
    reorder level. A batch expires soon when it still holds stock and expires within 30 days."""
    items = await _items(db, tenant_id)
    low = sum(1 for level, _, qty, _ in items if Decimal(qty) <= Decimal(level) and level > 0)
    batch_stock = (
        select(
            OpsMovement.item_id,
            OpsMovement.batch_no,
            func.sum(OpsMovement.qty).label("qty"),
        )
        .where(OpsMovement.tenant_id == tenant_id, OpsMovement.batch_no.is_not(None))
        .group_by(OpsMovement.item_id, OpsMovement.batch_no)
        .subquery()
    )
    expiring = await db.scalar(
        select(func.count(OpsBatch.id))
        .join(
            batch_stock,
            and_(
                batch_stock.c.item_id == OpsBatch.item_id,
                batch_stock.c.batch_no == OpsBatch.batch_no,
            ),
        )
        .where(
            OpsBatch.tenant_id == tenant_id,
            batch_stock.c.qty > 0,
            OpsBatch.expiry <= today + timedelta(days=30),
        )
    )
    in_transit = await db.scalar(
        select(func.count(OpsDispatch.id)).where(
            OpsDispatch.tenant_id == tenant_id, OpsDispatch.status == "dispatched"
        )
    )
    return Stock(
        items=len(items),
        below_reorder=low,
        expiring_batches=int(expiring or 0),
        dispatches_in_transit=int(in_transit or 0),
        stock_value=_value(items),
    )


async def pending_approvals(db: AsyncSession, tenant_id: int, reader: int) -> dict[str, int]:
    """Stock adjustments and purchase requisitions the reader may decide: not the ones they asked
    for."""
    adjustments = await db.scalar(
        select(func.count(OpsAdjustment.id)).where(
            OpsAdjustment.tenant_id == tenant_id,
            OpsAdjustment.status == "pending",
            OpsAdjustment.requested_by != reader,
        )
    )
    requisitions = await db.scalar(
        select(func.count(OpsRequisition.id)).where(
            OpsRequisition.tenant_id == tenant_id,
            OpsRequisition.status == "pending",
            OpsRequisition.requested_by != reader,
        )
    )
    return {"stock_adjustments": int(adjustments or 0), "requisitions": int(requisitions or 0)}
