"""Price books: named price lists (Retail, Wholesale, Distributor, Export USD...) and the discount
each role may give before a quote needs approval.

- A book holds a product's price from a minimum quantity, each tier with optional dates. One book
  may be the company's default.
- A customer (contact) or a deal may be given a book. A quote line takes its price from the deal's
  book, else the customer's, else the default; a book that is switched off or outside its dates is
  skipped, and so is one with no price for that product and quantity. Without any, the catalogue
  price stands.
- Quotes are in rupees with GST. A book in another currency is kept for reference and export price
  lists, but it never prices a rupee quote: the line keeps the next rupee price and says why.
- The book price is the line's list price. Selling below it counts as a discount, so the quote
  owner's role limit (or the company's) decides whether it needs approval. GST is unchanged.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core import gst
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import price_book_schemas as ps
from janus_api.crm.models import Contact, CrmProduct, Deal, Lead
from janus_api.crm.price_book_models import (
    CrmDiscountLimit,
    CrmPriceBook,
    CrmPriceBookEntry,
    CrmPriceBookLink,
)

RUPEES = "INR"


def can_assign(actor: Actor) -> bool:
    """Choosing a customer's book changes what counts as a discount, so it is a manager's call."""
    return "settings:manage" in actor.permissions or "quotes:approve" in actor.permissions


def _live(book: CrmPriceBook, on: date) -> bool:
    return (
        book.active
        and (book.valid_from is None or book.valid_from <= on)
        and (book.valid_to is None or book.valid_to >= on)
    )


def _qty(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


# ---------------------------------------------------------------------------------------------
# Choosing the price
# ---------------------------------------------------------------------------------------------


@dataclass
class Pick:
    book_id: int
    book_name: str
    source: str
    price_paise: int
    min_qty: Decimal


async def _link(db: AsyncSession, tenant_id: int, kind: str, record_id: int | None) -> int | None:
    if record_id is None:
        return None
    found = await db.scalar(
        select(CrmPriceBookLink.price_book_id).where(
            CrmPriceBookLink.tenant_id == tenant_id,
            CrmPriceBookLink.record_kind == kind,
            CrmPriceBookLink.record_id == record_id,
        )
    )
    return int(found) if found is not None else None


async def contact_of_deal(db: AsyncSession, tenant_id: int, deal_id: int) -> int | None:
    found = await db.scalar(
        select(Lead.contact_id)
        .join(Deal, (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id))
        .where(Deal.tenant_id == tenant_id, Deal.id == deal_id)
    )
    return int(found) if found is not None else None


async def candidates(
    db: AsyncSession, tenant_id: int, deal_id: int | None, contact_id: int | None
) -> list[tuple[CrmPriceBook, str]]:
    """The books to try, in order: the deal's, the customer's, the default (each once)."""
    ids: list[tuple[int, str]] = []
    deal_book = await _link(db, tenant_id, "deal", deal_id)
    if deal_book:
        ids.append((deal_book, "deal"))
    customer_book = await _link(db, tenant_id, "contact", contact_id)
    if customer_book:
        ids.append((customer_book, "customer"))
    default = await db.scalar(
        select(CrmPriceBook.id).where(
            CrmPriceBook.tenant_id == tenant_id, CrmPriceBook.is_default.is_(True)
        )
    )
    if default:
        ids.append((int(default), "default"))
    out: list[tuple[CrmPriceBook, str]] = []
    seen: set[int] = set()
    for book_id, source in ids:
        if book_id in seen:
            continue
        seen.add(book_id)
        book = await db.scalar(
            select(CrmPriceBook).where(
                CrmPriceBook.tenant_id == tenant_id, CrmPriceBook.id == book_id
            )
        )
        if book is not None:
            out.append((book, source))
    return out


async def _entry(
    db: AsyncSession, tenant_id: int, book_id: int, product_id: int, qty: Decimal, on: date
) -> CrmPriceBookEntry | None:
    """The tier that applies: the highest minimum quantity reached, among prices valid today."""
    found: CrmPriceBookEntry | None = await db.scalar(
        select(CrmPriceBookEntry)
        .where(
            CrmPriceBookEntry.tenant_id == tenant_id,
            CrmPriceBookEntry.price_book_id == book_id,
            CrmPriceBookEntry.product_id == product_id,
            CrmPriceBookEntry.active.is_(True),
            CrmPriceBookEntry.min_qty <= qty,
            or_(CrmPriceBookEntry.valid_from.is_(None), CrmPriceBookEntry.valid_from <= on),
            or_(CrmPriceBookEntry.valid_to.is_(None), CrmPriceBookEntry.valid_to >= on),
        )
        .order_by(
            CrmPriceBookEntry.min_qty.desc(),
            CrmPriceBookEntry.valid_from.desc().nulls_last(),
            CrmPriceBookEntry.id.desc(),
        )
        .limit(1)
    )
    return found


async def pick(
    db: AsyncSession,
    tenant_id: int,
    product_id: int,
    qty: Decimal,
    *,
    books: list[tuple[CrmPriceBook, str]],
    on: date,
) -> tuple[Pick | None, str | None]:
    """The book price for this product and quantity, and a note when a book was passed over."""
    note: str | None = None
    for book, source in books:
        if not _live(book, on):
            continue
        entry = await _entry(db, tenant_id, book.id, product_id, qty, on)
        if entry is None:
            continue
        if book.currency != RUPEES:
            note = note or (
                f"{book.name} is priced in {book.currency}. Quotes are in rupees, so its price"
                " was not used."
            )
            continue
        return Pick(book.id, book.name, source, entry.unit_price_paise, entry.min_qty), note
    return None, note


async def price_for_quote(
    db: AsyncSession, actor: Actor, quote_id: int, product_id: int, qty: Decimal
) -> ps.PriceOut:
    from janus_api.crm import quotes

    quote = await quotes.visible(db, actor, quote_id)
    product = await db.scalar(
        select(CrmProduct).where(
            CrmProduct.tenant_id == quote.tenant_id, CrmProduct.id == product_id
        )
    )
    if product is None:
        raise ApiError("not_found", "Product not found.", 404)
    contact_id = await contact_of_deal(db, quote.tenant_id, quote.deal_id)
    books = await candidates(db, quote.tenant_id, quote.deal_id, contact_id)
    chosen, note = await pick(db, quote.tenant_id, product_id, qty, books=books, on=quotes.today())
    catalogue = gst.to_paise(product.unit_price)
    return ps.PriceOut(
        productId=str(product_id),
        quantity=_qty(qty),
        unitPrice=gst.money(chosen.price_paise if chosen else catalogue),
        listPrice=gst.money(chosen.price_paise) if chosen else None,
        catalogPrice=gst.money(catalogue),
        priceBookId=str(chosen.book_id) if chosen else None,
        priceBookName=chosen.book_name if chosen else None,
        source=chosen.source if chosen else "catalogue",
        minQty=_qty(chosen.min_qty) if chosen else None,
        note=note,
    )


async def apply_books(
    db: AsyncSession, quote: Any, rows: list[Any], *, reprice: bool, keep_booked: bool = False
) -> None:
    """Sets each product line's list price from the books. With reprice, the unit price takes it
    too (a new quote); otherwise the typed price stays and is measured against it. With
    keep_booked, a line already priced from a book (a deal line) keeps its own price."""
    from janus_api.crm import quotes

    product_rows = [r for r in rows if r.product_id and r.kind == "item"]
    if not product_rows:
        return
    contact_id = await contact_of_deal(db, quote.tenant_id, quote.deal_id)
    books = await candidates(db, quote.tenant_id, quote.deal_id, contact_id)
    if not books:
        return
    on = quotes.today()
    for r in product_rows:
        booked = keep_booked and r.list_price_paise is not None
        chosen, _note = await pick(
            db, quote.tenant_id, r.product_id, r.quantity, books=books, on=on
        )
        if chosen is None:
            r.list_price_paise = r.price_book_id = None
            continue
        r.list_price_paise, r.price_book_id = chosen.price_paise, chosen.book_id
        if reprice and not booked:
            r.unit_price_paise = chosen.price_paise


# ---------------------------------------------------------------------------------------------
# Discount limits by role
# ---------------------------------------------------------------------------------------------


async def limits_by_role(db: AsyncSession, tenant_id: int) -> dict[str, Decimal]:
    return {
        r.role_name: r.max_pct
        for r in (
            await db.scalars(
                select(CrmDiscountLimit).where(CrmDiscountLimit.tenant_id == tenant_id)
            )
        ).all()
    }


async def owner_roles(db: AsyncSession, tenant_id: int, user_ids: set[int]) -> dict[int, str]:
    from janus_api.org.models import Membership, Role

    if not user_ids:
        return {}
    return {
        int(user_id): name
        for user_id, name in await db.execute(
            select(Membership.user_id, Role.name)
            .join(Role, Role.id == Membership.role_id)
            .where(Membership.tenant_id == tenant_id, Membership.user_id.in_(user_ids))
        )
    }


async def limits_for(
    db: AsyncSession, tenant_id: int, owner_ids: set[int], company: Decimal | None
) -> dict[int, Decimal | None]:
    """Each quote owner's discount limit: their role's, else the company's."""
    by_role = await limits_by_role(db, tenant_id)
    if not by_role:
        return {u: company for u in owner_ids}
    roles = await owner_roles(db, tenant_id, owner_ids)
    return {u: by_role.get(roles.get(u, ""), company) for u in owner_ids}


async def limit_for(db: AsyncSession, quote: Any, company: Decimal | None) -> Decimal | None:
    owner = quote.owner_id or quote.created_by
    if owner is None:
        return company
    return (await limits_for(db, quote.tenant_id, {int(owner)}, company))[int(owner)]


def _role_label(name: str) -> str:
    return name.replace("_", " ").capitalize()


async def limits_out(db: AsyncSession, actor: Actor) -> ps.LimitsOut:
    from janus_api.crm import quotes
    from janus_api.org.models import Role

    tenant_id = actor.session.tenant_id
    settings = await quotes.settings_of(db, tenant_id)
    by_role = await limits_by_role(db, tenant_id)
    roles = (
        await db.execute(
            select(Role.name, Role.permissions)
            .where(or_(Role.tenant_id.is_(None), Role.tenant_id == tenant_id))
            .order_by(Role.tenant_id.nulls_first(), Role.name)
        )
    ).all()
    out: list[ps.LimitOut] = []
    seen: set[str] = set()
    for name, perms in roles:
        # Only roles that can make quotes have a discount to limit.
        if name in seen or "leads:write" not in (perms or []):
            continue
        seen.add(name)
        limit = by_role.get(name)
        out.append(
            ps.LimitOut(
                role=name,
                label=_role_label(name),
                maxPct=format(limit, ".2f") if limit is not None else None,
                canApprove="quotes:approve" in (perms or []),
            )
        )
    return ps.LimitsOut(
        companyPct=format(settings.approval_above_pct, ".2f")
        if settings.approval_above_pct is not None
        else None,
        limits=out,
        canEdit="settings:manage" in actor.permissions,
    )


async def save_limits(db: AsyncSession, actor: Actor, data: ps.LimitsIn) -> ps.LimitsOut:
    tenant_id = actor.session.tenant_id
    known = {r.role for r in (await limits_out(db, actor)).limits}
    current = {
        r.role_name: r
        for r in (
            await db.scalars(
                select(CrmDiscountLimit)
                .where(CrmDiscountLimit.tenant_id == tenant_id)
                .with_for_update()
            )
        ).all()
    }
    changes: dict[str, str | None] = {}
    for item in data.limits:
        if item.role not in known:
            raise ApiError("unknown_role", f"There is no quoting role called {item.role}.", 422)
        row = current.get(item.role)
        if item.maxPct is None:
            if row is not None:
                await db.delete(row)
                changes[item.role] = None
            continue
        if row is None:
            row = CrmDiscountLimit(tenant_id=tenant_id, role_name=item.role, max_pct=item.maxPct)
            db.add(row)
        elif row.max_pct == item.maxPct:
            continue
        row.max_pct, row.updated_by, row.updated_at = item.maxPct, actor.user.id, now()
        changes[item.role] = format(item.maxPct, ".2f")
    await db.flush()
    if changes:
        record(
            db,
            "quote.discount_limits_changed",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            details={role: value or "company limit" for role, value in changes.items()},
        )
    return await limits_out(db, actor)


# ---------------------------------------------------------------------------------------------
# Books
# ---------------------------------------------------------------------------------------------


async def _book(db: AsyncSession, tenant_id: int, book_id: int, *, lock: bool = False) -> Any:
    query = select(CrmPriceBook).where(
        CrmPriceBook.tenant_id == tenant_id, CrmPriceBook.id == book_id
    )
    if lock:
        query = query.with_for_update()
    book = await db.scalar(query)
    if book is None:
        raise ApiError("not_found", "Price book not found.", 404)
    return book


async def _counts(db: AsyncSession, tenant_id: int) -> dict[int, list[int]]:
    acc: dict[int, list[int]] = {}
    for book_id, n in await db.execute(
        select(CrmPriceBookEntry.price_book_id, func.count())
        .where(CrmPriceBookEntry.tenant_id == tenant_id)
        .group_by(CrmPriceBookEntry.price_book_id)
    ):
        acc.setdefault(int(book_id), [0, 0, 0])[0] = int(n)
    for book_id, kind, n in await db.execute(
        select(CrmPriceBookLink.price_book_id, CrmPriceBookLink.record_kind, func.count())
        .where(CrmPriceBookLink.tenant_id == tenant_id)
        .group_by(CrmPriceBookLink.price_book_id, CrmPriceBookLink.record_kind)
    ):
        acc.setdefault(int(book_id), [0, 0, 0])[1 if kind == "contact" else 2] = int(n)
    return acc


def _out(book: CrmPriceBook, counts: list[int], on: date) -> ps.PriceBookOut:
    return ps.PriceBookOut(
        id=str(book.id),
        name=book.name,
        currency=book.currency,
        description=book.description or "",
        isDefault=book.is_default,
        active=book.active,
        validFrom=book.valid_from,
        validTo=book.valid_to,
        live=_live(book, on),
        entryCount=counts[0],
        customerCount=counts[1],
        dealCount=counts[2],
        updatedAt=book.updated_at,
    )


async def list_books(db: AsyncSession, actor: Actor) -> list[ps.PriceBookOut]:
    from janus_api.crm import quotes

    tenant_id = actor.session.tenant_id
    counts = await _counts(db, tenant_id)
    books = (
        await db.scalars(
            select(CrmPriceBook)
            .where(CrmPriceBook.tenant_id == tenant_id)
            .order_by(CrmPriceBook.is_default.desc(), func.lower(CrmPriceBook.name))
        )
    ).all()
    today = quotes.today()
    return [_out(b, counts.get(b.id, [0, 0, 0]), today) for b in books]


async def _links_out(
    db: AsyncSession, tenant_id: int, links: list[CrmPriceBookLink]
) -> list[ps.LinkOut]:
    names = {
        int(b.id): b.name
        for b in (
            await db.scalars(
                select(CrmPriceBook).where(
                    CrmPriceBook.tenant_id == tenant_id,
                    CrmPriceBook.id.in_({ln.price_book_id for ln in links}),
                )
            )
        ).all()
    }
    contacts = {ln.record_id for ln in links if ln.record_kind == "contact"}
    deal_ids = {ln.record_id for ln in links if ln.record_kind == "deal"}
    labels: dict[tuple[str, int], str] = {}
    if contacts:
        for cid, name, company in await db.execute(
            select(Contact.id, Contact.name, Contact.company).where(
                Contact.tenant_id == tenant_id, Contact.id.in_(contacts)
            )
        ):
            labels[("contact", int(cid))] = f"{name} ({company})" if company else name
    if deal_ids:
        for did, name in await db.execute(
            select(Deal.id, Deal.name).where(Deal.tenant_id == tenant_id, Deal.id.in_(deal_ids))
        ):
            labels[("deal", int(did))] = name
    return [
        ps.LinkOut(
            kind=ln.record_kind,
            recordId=str(ln.record_id),
            label=labels.get((ln.record_kind, ln.record_id), "Removed record"),
            priceBookId=str(ln.price_book_id),
            priceBookName=names.get(ln.price_book_id, ""),
        )
        for ln in links
    ]


async def get_book(db: AsyncSession, actor: Actor, book_id: int) -> ps.PriceBookDetail:
    from janus_api.crm import quotes

    tenant_id = actor.session.tenant_id
    book = await _book(db, tenant_id, book_id)
    counts = (await _counts(db, tenant_id)).get(book.id, [0, 0, 0])
    entries = (
        await db.execute(
            select(CrmPriceBookEntry, CrmProduct)
            .join(
                CrmProduct,
                (CrmProduct.id == CrmPriceBookEntry.product_id)
                & (CrmProduct.tenant_id == CrmPriceBookEntry.tenant_id),
            )
            .where(
                CrmPriceBookEntry.tenant_id == tenant_id,
                CrmPriceBookEntry.price_book_id == book.id,
            )
            .order_by(func.lower(CrmProduct.name), CrmPriceBookEntry.min_qty)
        )
    ).all()
    links = list(
        (
            await db.scalars(
                select(CrmPriceBookLink)
                .where(
                    CrmPriceBookLink.tenant_id == tenant_id,
                    CrmPriceBookLink.price_book_id == book.id,
                )
                .order_by(CrmPriceBookLink.id)
            )
        ).all()
    )
    base = _out(book, counts, quotes.today())
    return ps.PriceBookDetail(
        **base.model_dump(),
        entries=[
            ps.EntryOut(
                id=str(e.id),
                productId=str(p.id),
                productName=p.name,
                sku=p.sku,
                catalogPrice=format(p.unit_price, ".2f"),
                minQty=_qty(e.min_qty),
                unitPrice=gst.money(e.unit_price_paise),
                validFrom=e.valid_from,
                validTo=e.valid_to,
                active=e.active,
            )
            for e, p in entries
        ],
        links=await _links_out(db, tenant_id, links),
        canEdit="settings:manage" in actor.permissions,
    )


def _check_dates(start: date | None, end: date | None, what: str) -> None:
    if start and end and end < start:
        raise ApiError("invalid_dates", f"{what}: the end date is before the start date.", 422)


async def _write_entries(
    db: AsyncSession, tenant_id: int, book: CrmPriceBook, entries: list[ps.EntryIn]
) -> None:
    ids = {int(e.productId) for e in entries}
    known = (
        set(
            (
                await db.scalars(
                    select(CrmProduct.id).where(
                        CrmProduct.tenant_id == tenant_id, CrmProduct.id.in_(ids)
                    )
                )
            ).all()
        )
        if ids
        else set()
    )
    seen: set[tuple[int, Decimal, date | None]] = set()
    rows: list[CrmPriceBookEntry] = []
    for n, e in enumerate(entries, 1):
        pid = int(e.productId)
        if pid not in known:
            raise ApiError("not_found", f"Row {n}: the product was not found.", 404)
        _check_dates(e.validFrom, e.validTo, f"Row {n}")
        key = (pid, e.minQty.normalize(), e.validFrom)
        if key in seen:
            raise ApiError(
                "duplicate_tier",
                f"Row {n}: this product already has a price from that quantity and date.",
                422,
            )
        seen.add(key)
        rows.append(
            CrmPriceBookEntry(
                tenant_id=tenant_id,
                price_book_id=book.id,
                product_id=pid,
                min_qty=e.minQty,
                unit_price_paise=gst.to_paise(e.unitPrice),
                valid_from=e.validFrom,
                valid_to=e.validTo,
                active=e.active,
            )
        )
    for old in (
        await db.scalars(
            select(CrmPriceBookEntry).where(
                CrmPriceBookEntry.tenant_id == tenant_id,
                CrmPriceBookEntry.price_book_id == book.id,
            )
        )
    ).all():
        await db.delete(old)
    await db.flush()
    db.add_all(rows)


async def save_book(
    db: AsyncSession, actor: Actor, book_id: int | None, data: ps.PriceBookIn
) -> ps.PriceBookDetail:
    tenant_id = actor.session.tenant_id
    _check_dates(data.validFrom, data.validTo, "The book")
    name = " ".join(data.name.split())
    clash = await db.scalar(
        select(CrmPriceBook.id).where(
            CrmPriceBook.tenant_id == tenant_id,
            func.lower(CrmPriceBook.name) == name.lower(),
            CrmPriceBook.id != (book_id or 0),
        )
    )
    if clash is not None:
        raise ApiError("duplicate_name", f"There is already a price book called {name}.", 409)
    book = (
        CrmPriceBook(tenant_id=tenant_id, created_by=actor.user.id, is_default=False)
        if book_id is None
        else await _book(db, tenant_id, book_id, lock=True)
    )
    if data.isDefault and not book.is_default:
        # Only one default: the old one stops being it first (a unique index holds this).
        await db.execute(
            update(CrmPriceBook)
            .where(CrmPriceBook.tenant_id == tenant_id, CrmPriceBook.is_default.is_(True))
            .values(is_default=False)
            .execution_options(synchronize_session=False)
        )
    book.name, book.currency, book.description = name, data.currency, data.description.strip()
    book.is_default, book.active = data.isDefault, data.active
    book.valid_from, book.valid_to, book.updated_at = data.validFrom, data.validTo, now()
    if book_id is None:
        db.add(book)
    await db.flush()
    await _write_entries(db, tenant_id, book, data.entries)
    await db.flush()
    record(
        db,
        "price_book.created" if book_id is None else "price_book.updated",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "price_book_id": book.id,
            "name": book.name,
            "currency": book.currency,
            "default": book.is_default,
            "active": book.active,
            "entries": len(data.entries),
        },
    )
    return await get_book(db, actor, book.id)


async def delete_book(db: AsyncSession, actor: Actor, book_id: int) -> None:
    tenant_id = actor.session.tenant_id
    book = await _book(db, tenant_id, book_id, lock=True)
    record(
        db,
        "price_book.deleted",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"price_book_id": book.id, "name": book.name},
    )
    await db.delete(book)
    await db.flush()


# ---------------------------------------------------------------------------------------------
# Assignments
# ---------------------------------------------------------------------------------------------


async def set_link(db: AsyncSession, actor: Actor, data: ps.LinkIn) -> ps.LinkOut | None:
    from janus_api.crm import deals, service

    tenant_id = actor.session.tenant_id
    record_id = int(data.recordId)
    if data.kind == "deal":
        await deals.get(db, actor, record_id)
    else:
        # Only a customer this person may see (404 otherwise, as everywhere in the CRM).
        await service.get_contact(db, tenant_id, actor.user.id, actor.permissions, record_id)
    row = await db.scalar(
        select(CrmPriceBookLink)
        .where(
            CrmPriceBookLink.tenant_id == tenant_id,
            CrmPriceBookLink.record_kind == data.kind,
            CrmPriceBookLink.record_id == record_id,
        )
        .with_for_update()
    )
    details: dict[str, str | int | bool] = {"kind": data.kind, "record_id": record_id}
    if data.priceBookId is None:
        if row is not None:
            details["removed_price_book_id"] = row.price_book_id
            await db.delete(row)
            await db.flush()
            record(
                db,
                "price_book.unassigned",
                user_id=actor.user.id,
                tenant_id=tenant_id,
                details=details,
            )
        return None
    book = await _book(db, tenant_id, int(data.priceBookId))
    if row is None:
        row = CrmPriceBookLink(
            tenant_id=tenant_id,
            record_kind=data.kind,
            record_id=record_id,
            price_book_id=book.id,
            created_by=actor.user.id,
        )
        db.add(row)
    else:
        row.price_book_id, row.created_by = book.id, actor.user.id
    await db.flush()
    details["price_book_id"] = book.id
    record(db, "price_book.assigned", user_id=actor.user.id, tenant_id=tenant_id, details=details)
    return (await _links_out(db, tenant_id, [row]))[0]


async def applies_to_deal(db: AsyncSession, actor: Actor, deal_id: int) -> ps.AppliesOut:
    from janus_api.crm import deals, quotes

    tenant_id = actor.session.tenant_id
    await deals.get(db, actor, deal_id)
    contact_id = await contact_of_deal(db, tenant_id, deal_id)
    links = list(
        (
            await db.scalars(
                select(CrmPriceBookLink).where(
                    CrmPriceBookLink.tenant_id == tenant_id,
                    or_(
                        (CrmPriceBookLink.record_kind == "deal")
                        & (CrmPriceBookLink.record_id == deal_id),
                        (CrmPriceBookLink.record_kind == "contact")
                        & (CrmPriceBookLink.record_id == (contact_id or 0)),
                    ),
                )
            )
        ).all()
    )
    outs = await _links_out(db, tenant_id, links)
    deal_book = next((o for o in outs if o.kind == "deal"), None)
    customer_book = next((o for o in outs if o.kind == "contact"), None)
    default = await db.scalar(
        select(CrmPriceBook).where(
            CrmPriceBook.tenant_id == tenant_id, CrmPriceBook.is_default.is_(True)
        )
    )
    today = quotes.today()
    effective: tuple[CrmPriceBook, str] | None = next(
        (
            (b, s)
            for b, s in await candidates(db, tenant_id, deal_id, contact_id)
            if _live(b, today) and b.currency == RUPEES
        ),
        None,
    )
    return ps.AppliesOut(
        contactId=str(contact_id) if contact_id else None,
        dealBook=deal_book,
        customerBook=customer_book,
        defaultBookId=str(default.id) if default else None,
        defaultBookName=default.name if default else None,
        effectiveBookId=str(effective[0].id) if effective else None,
        effectiveBookName=effective[0].name if effective else None,
        source=effective[1] if effective else "none",
        canAssign=can_assign(actor),
    )


async def books_for_contacts(
    db: AsyncSession, tenant_id: int, contact_ids: list[int]
) -> dict[int, str]:
    """Each customer's own price book name, for the customer list."""
    if not contact_ids:
        return {}
    return {
        int(record_id): name
        for record_id, name in await db.execute(
            select(CrmPriceBookLink.record_id, CrmPriceBook.name)
            .join(
                CrmPriceBook,
                (CrmPriceBook.id == CrmPriceBookLink.price_book_id)
                & (CrmPriceBook.tenant_id == CrmPriceBookLink.tenant_id),
            )
            .where(
                CrmPriceBookLink.tenant_id == tenant_id,
                CrmPriceBookLink.record_kind == "contact",
                CrmPriceBookLink.record_id.in_(contact_ids),
            )
        )
    }


async def applies_to_contact(db: AsyncSession, actor: Actor, contact_id: int) -> ps.CustomerBookOut:
    """The customer's own book, the company's default, and which one prices their deals."""
    from janus_api.crm import quotes, service

    tenant_id = actor.session.tenant_id
    await service.get_contact(db, tenant_id, actor.user.id, actor.permissions, contact_id)
    link = await db.scalar(
        select(CrmPriceBookLink).where(
            CrmPriceBookLink.tenant_id == tenant_id,
            CrmPriceBookLink.record_kind == "contact",
            CrmPriceBookLink.record_id == contact_id,
        )
    )
    own = (await _links_out(db, tenant_id, [link]))[0] if link is not None else None
    default = await db.scalar(
        select(CrmPriceBook).where(
            CrmPriceBook.tenant_id == tenant_id, CrmPriceBook.is_default.is_(True)
        )
    )
    today = quotes.today()
    effective = next(
        (
            (b, s)
            for b, s in await candidates(db, tenant_id, None, contact_id)
            if _live(b, today) and b.currency == RUPEES
        ),
        None,
    )
    source: Literal["customer", "default", "none"] = "none"
    if effective is not None:
        source = "customer" if effective[1] == "customer" else "default"
    return ps.CustomerBookOut(
        contactId=str(contact_id),
        customerBook=own,
        defaultBookId=str(default.id) if default else None,
        defaultBookName=default.name if default else None,
        effectiveBookId=str(effective[0].id) if effective else None,
        effectiveBookName=effective[0].name if effective else None,
        source=source,
        canAssign=can_assign(actor),
    )
