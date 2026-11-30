"""Deal line items: products and services on a deal, whose total is the deal's value.

Every change goes through the deal: only people who may see the deal may change its items, a won or
lost deal's items are fixed (reopen it first), and a change in the total moves the deal's amount
with a new version and a line in its history, like any other edit.

Price books apply here as on a quote: a catalogue line is priced from the deal's book, else the
customer's, else the company's default (crm/price_books.py), at the tier for its quantity, and the
server works that price out itself. The book price is the line's list price: a unit price below it
counts as a discount, measured against the deal owner's discount limit, and a quote made from the
deal keeps the deal's price and goes to approval when it is above that limit.
"""

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core import gst
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import deals, field_security, price_books, schemas
from janus_api.crm.models import CrmProduct, Deal, DealItem, Lead
from janus_api.crm.price_book_models import CrmPriceBook

CENT = Decimal("0.01")


def _taxable(item: DealItem) -> Decimal:
    return gst.rupees(
        gst.line_taxable(gst.Line(item.quantity, item.unit_price, item.discount_pct, item.gst_rate))
    )


def book_discount(item: DealItem) -> Decimal:
    """The line's discount in percent: from the book's price when it has one, else its own."""
    if not item.list_price_paise:
        return Decimal(item.discount_pct)
    at_list = gst.gross(item.quantity, item.list_price_paise)
    if at_list <= 0:
        return Decimal(0)
    taxable = gst.line_taxable(
        gst.Line(item.quantity, item.unit_price, item.discount_pct, item.gst_rate)
    )
    return max(Decimal(0), Decimal((at_list - taxable) * 100) / at_list).quantize(CENT)


@dataclass
class _Context:
    """What every line's output needs once: book names and the deal owner's discount limit."""

    books: dict[int, str]
    limit: Decimal | None


async def _context(db: AsyncSession, deal: Deal, items: list[DealItem]) -> _Context:
    from janus_api.crm import quotes

    ids = {i.price_book_id for i in items if i.price_book_id}
    books: dict[int, str] = {}
    if ids:
        books = {
            int(b.id): b.name
            for b in (
                await db.scalars(
                    select(CrmPriceBook).where(
                        CrmPriceBook.tenant_id == deal.tenant_id, CrmPriceBook.id.in_(ids)
                    )
                )
            ).all()
        }
    settings = await quotes.settings_of(db, deal.tenant_id)
    owner = deal.owner_id
    if owner is None:
        owner = await db.scalar(
            select(Lead.owner_id).where(Lead.tenant_id == deal.tenant_id, Lead.id == deal.lead_id)
        )
    if owner is None:
        return _Context(books, settings.approval_above_pct)
    limits = await price_books.limits_for(
        db, deal.tenant_id, {int(owner)}, settings.approval_above_pct
    )
    return _Context(books, limits[int(owner)])


def _out(item: DealItem, ctx: _Context, product_name: str | None = None) -> schemas.DealItemOut:
    off = book_discount(item)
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
        listPrice=gst.money(item.list_price_paise) if item.list_price_paise is not None else None,
        priceBookId=str(item.price_book_id) if item.price_book_id else None,
        priceBookName=ctx.books.get(item.price_book_id) if item.price_book_id else None,
        bookDiscountPct=format(off, ".2f"),
        needsApproval=ctx.limit is not None and off > ctx.limit,
        limitPct=format(ctx.limit, ".2f") if ctx.limit is not None else None,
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
    deal = (await deals.get(db, actor, deal_id))[0]
    rows = (
        await db.execute(
            select(DealItem, CrmProduct.name)
            .outerjoin(CrmProduct, CrmProduct.id == DealItem.product_id)
            .where(DealItem.tenant_id == actor.session.tenant_id, DealItem.deal_id == deal_id)
            .order_by(DealItem.id)
        )
    ).all()
    ctx = await _context(db, deal, [item for item, _ in rows])
    return [_out(item, ctx, name) for item, name in rows]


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


async def _product(db: AsyncSession, tenant_id: int, product_id: str | int) -> CrmProduct:
    if isinstance(product_id, str) and not product_id.isdigit():
        raise ApiError("not_found", "Product not found.", 404)
    product = await db.scalar(
        select(CrmProduct).where(
            CrmProduct.tenant_id == tenant_id, CrmProduct.id == int(product_id)
        )
    )
    if product is None:
        raise ApiError("not_found", "Product not found.", 404)
    return product


async def _books(db: AsyncSession, tenant_id: int, deal_id: int) -> list[tuple[CrmPriceBook, str]]:
    contact_id = await price_books.contact_of_deal(db, tenant_id, deal_id)
    return await price_books.candidates(db, tenant_id, deal_id, contact_id)


async def _pick(
    db: AsyncSession,
    tenant_id: int,
    product_id: int,
    qty: Decimal,
    books: list[tuple[CrmPriceBook, str]],
) -> tuple[price_books.Pick | None, str | None]:
    from janus_api.crm import quotes

    return await price_books.pick(db, tenant_id, product_id, qty, books=books, on=quotes.today())


async def price_for_deal(
    db: AsyncSession, actor: Actor, deal_id: int, product_id: int, qty: Decimal
) -> schemas.DealPriceOut:
    """The price a new line of this product and quantity starts at on this deal."""
    tenant_id = actor.session.tenant_id
    deal = (await deals.get(db, actor, deal_id))[0]
    product = await _product(db, tenant_id, product_id)
    chosen, note = await _pick(db, tenant_id, product.id, qty, await _books(db, tenant_id, deal_id))
    catalogue = gst.to_paise(product.unit_price)
    limit = (await _context(db, deal, [])).limit
    return schemas.DealPriceOut(
        productId=str(product.id),
        quantity=price_books._qty(qty),
        unitPrice=gst.money(chosen.price_paise if chosen else catalogue),
        listPrice=gst.money(chosen.price_paise) if chosen else None,
        catalogPrice=gst.money(catalogue),
        priceBookId=str(chosen.book_id) if chosen else None,
        priceBookName=chosen.book_name if chosen else None,
        source=chosen.source if chosen else "catalogue",
        minQty=price_books._qty(chosen.min_qty) if chosen else None,
        note=note,
        limitPct=format(limit, ".2f") if limit is not None else None,
    )


async def _one(db: AsyncSession, deal: Deal, item: DealItem) -> schemas.DealItemOut:
    name = None
    if item.product_id:
        product = await db.get(CrmProduct, item.product_id)
        name = product.name if product else None
    return _out(item, await _context(db, deal, [item]), name)


async def add_item(
    db: AsyncSession, actor: Actor, deal_id: int, data: schemas.DealItemIn
) -> schemas.DealItemOut:
    tenant_id = actor.session.tenant_id
    deal = await _open_deal(db, actor, deal_id)
    product: CrmProduct | None = None
    chosen: price_books.Pick | None = None
    if data.productId:
        product = await _product(db, tenant_id, data.productId)
        chosen, _note = await _pick(
            db, tenant_id, product.id, data.quantity, await _books(db, tenant_id, deal_id)
        )
    if data.unitPrice is not None:
        unit_price = data.unitPrice
    elif chosen is not None:
        unit_price = gst.rupees(chosen.price_paise)
    elif product is not None:
        unit_price = product.unit_price
    else:
        raise ApiError("item_needs_price", "Enter the line's unit price.", 422)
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
        unit_price=unit_price,
        discount_pct=data.discountPct,
        hsn=data.hsn or (product.hsn if product else None),
        gst_rate=rate,
        unit=unit,
        list_price_paise=chosen.price_paise if chosen else None,
        price_book_id=chosen.book_id if chosen else None,
    )
    if not item.description:
        raise ApiError(
            "item_needs_description", "Describe the line or choose one from the catalogue.", 422
        )
    db.add(item)
    await db.flush()
    await _recalc(db, actor, deal)
    details: dict[str, int | str] = {"deal_id": deal_id, "item_id": item.id}
    if chosen is not None:
        details["price_book_id"] = chosen.book_id
    record(db, "deal.item_added", user_id=actor.user.id, tenant_id=tenant_id, details=details)
    return await _one(db, deal, item)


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
    if data.quantity is not None and data.quantity != item.quantity and item.product_id:
        # A new quantity may reach another tier: the book price is worked out again, and a line
        # sold at the book's price moves with it.
        at_book = (
            item.list_price_paise is not None
            and gst.to_paise(item.unit_price) == item.list_price_paise
        )
        chosen, _note = await _pick(
            db, tenant_id, item.product_id, data.quantity, await _books(db, tenant_id, deal_id)
        )
        item.list_price_paise = chosen.price_paise if chosen else None
        item.price_book_id = chosen.book_id if chosen else None
        if at_book and chosen is not None and data.unitPrice is None:
            item.unit_price = gst.rupees(chosen.price_paise)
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
    return await _one(db, deal, item)


async def reprice(db: AsyncSession, actor: Actor, deal_id: int) -> list[schemas.DealItemOut]:
    """Every catalogue line takes the book's price for its quantity again (after the deal's or
    the customer's book changed). Typed-in lines and line discounts stay as they are."""
    if "amount" in field_security.current().locked:
        raise field_security.refuse("amount")
    tenant_id = actor.session.tenant_id
    deal = await _open_deal(db, actor, deal_id)
    books = await _books(db, tenant_id, deal_id)
    changed = 0
    for item in await items_of(db, tenant_id, deal_id):
        if not item.product_id:
            continue
        chosen, _note = await _pick(db, tenant_id, item.product_id, item.quantity, books)
        before = (item.unit_price, item.list_price_paise, item.price_book_id)
        item.list_price_paise = chosen.price_paise if chosen else None
        item.price_book_id = chosen.book_id if chosen else None
        if chosen is not None:
            item.unit_price = gst.rupees(chosen.price_paise)
        if (item.unit_price, item.list_price_paise, item.price_book_id) != before:
            changed += 1
    await db.flush()
    await _recalc(db, actor, deal)
    record(
        db,
        "deal.items_repriced",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"deal_id": deal_id, "lines_changed": changed},
    )
    return await list_items(db, actor, deal_id)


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
