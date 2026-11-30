"""Deal line items: products and services on a deal, whose total is the deal's value.

Every change goes through the deal: only people who may see the deal may change its items, a won or
lost deal's items are fixed (reopen it first), and a change in the total moves the deal's amount
with a new version and a line in its history, like any other edit.
"""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core import gst
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import deals, schemas
from janus_api.crm.models import CrmProduct, Deal, DealItem


def _taxable(item: DealItem) -> Decimal:
    return gst.rupees(
        gst.line_taxable(gst.Line(item.quantity, item.unit_price, item.discount_pct, item.gst_rate))
    )


def _out(item: DealItem, product_name: str | None = None) -> schemas.DealItemOut:
    return schemas.DealItemOut(
        id=str(item.id),
        productId=str(item.product_id) if item.product_id else None,
        productName=product_name,
        description=item.description,
        quantity=format(item.quantity, ".2f"),
        unitPrice=format(item.unit_price, ".2f"),
        discountPct=format(item.discount_pct, ".2f"),
        hsn=item.hsn,
        unit=item.unit,
        gstRate=format(item.gst_rate, ".2f"),
        lineTotal=format(_taxable(item), ".2f"),
        createdAt=item.created_at,
    )


async def items_of(db: AsyncSession, tenant_id: int, deal_id: int) -> list[DealItem]:
    return list(
        (
            await db.scalars(
                select(DealItem)
                .where(DealItem.tenant_id == tenant_id, DealItem.deal_id == deal_id)
                .order_by(DealItem.id)
            )
        ).all()
    )


async def list_items(db: AsyncSession, actor: Actor, deal_id: int) -> list[schemas.DealItemOut]:
    await deals.get(db, actor, deal_id)
    rows = (
        await db.execute(
            select(DealItem, CrmProduct.name)
            .outerjoin(CrmProduct, CrmProduct.id == DealItem.product_id)
            .where(DealItem.tenant_id == actor.session.tenant_id, DealItem.deal_id == deal_id)
            .order_by(DealItem.id)
        )
    ).all()
    return [_out(item, name) for item, name in rows]


async def _open_deal(db: AsyncSession, actor: Actor, deal_id: int) -> Deal:
    """The deal, locked, if this person may see it and it is still open."""
    deal = (await deals.get(db, actor, deal_id, lock=True))[0]
    if deal.stage in ("won", "lost"):
        raise ApiError(
            "deal_closed",
            "This deal is closed, so its pricing is fixed. Reopen it to change it.",
            409,
        )
    return deal


async def _recalc(db: AsyncSession, actor: Actor, deal: Deal) -> None:
    items = await items_of(db, deal.tenant_id, deal.id)
    total = sum((_taxable(i) for i in items), Decimal(0))
    deals.set_amount(db, deal, actor.user.id, total, "line_items", now())
    await db.flush()


async def add_item(
    db: AsyncSession, actor: Actor, deal_id: int, data: schemas.DealItemIn
) -> schemas.DealItemOut:
    tenant_id = actor.session.tenant_id
    deal = await _open_deal(db, actor, deal_id)
    product: CrmProduct | None = None
    if data.productId:
        if not data.productId.isdigit():
            raise ApiError("not_found", "Product not found.", 404)
        product = await db.scalar(
            select(CrmProduct).where(
                CrmProduct.tenant_id == tenant_id, CrmProduct.id == int(data.productId)
            )
        )
        if product is None:
            raise ApiError("not_found", "Product not found.", 404)
    rate = data.gstRate if data.gstRate is not None else Decimal(18)
    if data.gstRate is None and product is not None and gst.valid_rate(product.tax_pct):
        rate = product.tax_pct
    unit = (data.unit or "").strip().upper() or (
        product.unit.strip().upper()[:10]
        if product and product.unit and product.unit != "unit"
        else None
    )
    item = DealItem(
        tenant_id=tenant_id,
        deal_id=deal_id,
        product_id=product.id if product else None,
        description=(data.description.strip() or (product.name if product else "")),
        quantity=data.quantity,
        unit_price=data.unitPrice,
        discount_pct=data.discountPct,
        hsn=data.hsn or (product.hsn if product else None),
        gst_rate=rate,
        unit=unit,
    )
    if not item.description:
        raise ApiError(
            "item_needs_description", "Describe the line or choose one from the catalogue.", 422
        )
    db.add(item)
    await db.flush()
    await _recalc(db, actor, deal)
    record(
        db,
        "deal.item_added",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"deal_id": deal_id, "item_id": item.id},
    )
    return _out(item, product.name if product else None)


async def update_item(
    db: AsyncSession, actor: Actor, deal_id: int, item_id: int, data: schemas.DealItemUpdate
) -> schemas.DealItemOut:
    tenant_id = actor.session.tenant_id
    deal = await _open_deal(db, actor, deal_id)
    item = await db.scalar(
        select(DealItem)
        .where(DealItem.tenant_id == tenant_id, DealItem.deal_id == deal_id, DealItem.id == item_id)
        .with_for_update()
    )
    if item is None:
        raise ApiError("not_found", "Pricing line not found.", 404)
    sent = data.model_fields_set
    if data.description is not None:
        item.description = data.description.strip() or item.description
    if data.quantity is not None:
        item.quantity = data.quantity
    if data.unitPrice is not None:
        item.unit_price = data.unitPrice
    if data.discountPct is not None:
        item.discount_pct = data.discountPct
    if "hsn" in sent:
        item.hsn = data.hsn
    if data.gstRate is not None:
        item.gst_rate = data.gstRate
    if "unit" in sent:
        item.unit = (data.unit or "").strip().upper() or None
    await db.flush()
    await _recalc(db, actor, deal)
    record(
        db,
        "deal.item_updated",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"deal_id": deal_id, "item_id": item.id},
    )
    name = None
    if item.product_id:
        product = await db.get(CrmProduct, item.product_id)
        name = product.name if product else None
    return _out(item, name)


async def remove_item(db: AsyncSession, actor: Actor, deal_id: int, item_id: int) -> None:
    tenant_id = actor.session.tenant_id
    deal = await _open_deal(db, actor, deal_id)
    item = await db.scalar(
        select(DealItem).where(
            DealItem.tenant_id == tenant_id, DealItem.deal_id == deal_id, DealItem.id == item_id
        )
    )
    if item is None:
        raise ApiError("not_found", "Pricing line not found.", 404)
    await db.delete(item)
    await db.flush()
    await _recalc(db, actor, deal)
    record(
        db,
        "deal.item_removed",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"deal_id": deal_id, "item_id": item_id},
    )
