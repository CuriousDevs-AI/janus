"""Quotes: a priced offer to the customer, with GST, made from the deal's items.

- Only people who may see the deal see or change its quotes.
- GST is split CGST + SGST within the seller's state and IGST across states, decided from the
  company's GSTIN and the customer's GSTIN or state; when either is unknown, the person says which.
- A quote moves draft -> sent -> accepted / rejected / expired (a draft may be accepted or rejected
  directly: many customers say yes on WhatsApp). Accepted is final: the deal is won at the quote's
  value. Only one quote per deal can be accepted.
- Revising takes the deal's current items and keeps the old version.
- Finance raises the invoice from an accepted quote (finance/records.py), once per quote.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import crm_access, deal_items, deals, gst, schemas
from janus_api.crm.models import (
    Contact,
    CrmAccount,
    CrmQuote,
    CrmQuoteItem,
    CrmQuoteVersion,
    Deal,
    Lead,
)

NEXT: dict[str, set[str]] = {
    "draft": {"sent", "accepted", "rejected"},
    "sent": {"accepted", "rejected", "expired"},
    "accepted": set(),
    "rejected": set(),
    "expired": set(),
}
_MONEY = Decimal("0.01")


def _money(value: Decimal) -> str:
    return format(value.quantize(_MONEY), ".2f")


def _item_out(qi: CrmQuoteItem) -> schemas.QuoteItemOut:
    line = gst.Line(qi.quantity, qi.unit_price, qi.discount_pct, int(qi.tax_pct))
    return schemas.QuoteItemOut(
        id=str(qi.id),
        description=qi.description,
        hsn=qi.hsn,
        quantity=format(qi.quantity, ".2f"),
        unitPrice=format(qi.unit_price, ".2f"),
        discountPct=format(qi.discount_pct, ".2f"),
        taxPct=format(qi.tax_pct, ".2f"),
        lineTotal=_money(gst.rupees(gst.line_taxable(line))),
    )


async def _outputs(db: AsyncSession, quotes: list[CrmQuote]) -> list[schemas.QuoteOut]:
    from janus_api.finance import overview as finance

    if not quotes:
        return []
    for q in quotes:
        # Times the database fills in are not loaded after a write; load them here, not lazily.
        stale = {"created_at", "updated_at"} & inspect(q).unloaded
        if stale:
            await db.refresh(q, sorted(stale))
    tenant_id = quotes[0].tenant_id
    ids = [q.id for q in quotes]
    items: dict[int, list[CrmQuoteItem]] = {}
    for qi in (
        await db.scalars(
            select(CrmQuoteItem).where(CrmQuoteItem.quote_id.in_(ids)).order_by(CrmQuoteItem.id)
        )
    ).all():
        items.setdefault(qi.quote_id, []).append(qi)
    labels = {
        int(r.id): (r.name, r.customer)
        for r in await db.execute(
            select(
                Deal.id,
                Deal.name,
                Contact.name.label("customer"),
            )
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(Deal.tenant_id == tenant_id, Deal.id.in_({q.deal_id for q in quotes}))
        )
    }
    creators = {
        int(u.id): u.name
        for u in (
            await db.scalars(
                select(User).where(User.id.in_({q.created_by for q in quotes if q.created_by}))
            )
        ).all()
    }
    invoices = await finance.invoices_for_quotes(db, tenant_id, ids)
    out = []
    for q in quotes:
        deal_name, customer = labels.get(q.deal_id, (None, None))
        invoice = invoices.get(q.id)
        out.append(
            schemas.QuoteOut(
                id=str(q.id),
                dealId=str(q.deal_id),
                number=q.number,
                version=q.version or 1,
                status=q.status,
                validUntil=q.valid_until,
                notes=q.notes,
                sameState=q.same_state,
                taxable=_money(q.taxable),
                cgst=_money(q.cgst),
                sgst=_money(q.sgst),
                igst=_money(q.igst),
                total=_money(q.total),
                dealName=deal_name,
                customerName=customer,
                sentAt=q.sent_at,
                acceptedAt=q.accepted_at,
                invoiceId=str(invoice[0]) if invoice else None,
                invoiceNumber=invoice[1] if invoice else None,
                createdBy=str(q.created_by) if q.created_by else None,
                createdByName=creators.get(q.created_by) if q.created_by else None,
                items=[_item_out(qi) for qi in items.get(q.id, [])],
                createdAt=q.created_at,
                updatedAt=q.updated_at,
            )
        )
    return out


async def _visible(
    db: AsyncSession, actor: Actor, quote_id: int, *, lock: bool = False
) -> CrmQuote:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    query = select(CrmQuote).where(
        CrmQuote.tenant_id == actor.session.tenant_id,
        CrmQuote.id == quote_id,
        CrmQuote.deal_id.in_(select(Deal.id).where(*scope.deals())),
    )
    if lock:
        query = query.with_for_update()
    quote = await db.scalar(query)
    if quote is None:
        raise ApiError("not_found", "Quote not found.", 404)
    return quote


async def list_quotes(
    db: AsyncSession, actor: Actor, deal_id: int | None = None, status: str | None = None
) -> list[schemas.QuoteOut]:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    query = select(CrmQuote).where(
        CrmQuote.tenant_id == actor.session.tenant_id,
        CrmQuote.deal_id.in_(select(Deal.id).where(*scope.deals())),
    )
    if deal_id is not None:
        await deals.get(db, actor, deal_id)
        query = query.where(CrmQuote.deal_id == deal_id)
    if status is not None:
        query = query.where(CrmQuote.status == status)
    rows = (await db.scalars(query.order_by(CrmQuote.created_at.desc()).limit(500))).all()
    return await _outputs(db, list(rows))


async def get_quote(db: AsyncSession, actor: Actor, quote_id: int) -> schemas.QuoteOut:
    return (await _outputs(db, [await _visible(db, actor, quote_id)]))[0]


async def _buyer(db: AsyncSession, contact: Contact) -> tuple[str | None, str | None]:
    """The customer's GSTIN and state: from their company account, else their own record."""
    if contact.account_id is not None:
        account = await db.get(CrmAccount, contact.account_id)
        if account is not None and (account.gstin or account.place_of_supply):
            return account.gstin, account.place_of_supply
    return contact.gstin, contact.place_of_supply


async def setup(db: AsyncSession, actor: Actor, deal_id: int) -> schemas.QuoteSetup:
    from janus_api.portfolio import overview as portfolio

    _deal, _lead, contact, _owner = await deals.get(db, actor, deal_id)
    seller = await portfolio.seller(db, actor.session.tenant_id)
    buyer_gstin, buyer_state = await _buyer(db, contact)
    seller_code = gst.state_code(seller.gstin, seller.state)
    buyer_code = gst.state_code(buyer_gstin, buyer_state)
    items = await deal_items.items_of(db, actor.session.tenant_id, deal_id)
    return schemas.QuoteSetup(
        sameState=gst.same_state(seller_code, buyer_code),
        sellerGstin=seller.gstin,
        sellerState=gst.STATES.get(seller_code or "") or seller.state,
        buyerGstin=buyer_gstin,
        buyerState=gst.STATES.get(buyer_code or "") or buyer_state,
        missingHsn=sum(1 for i in items if not i.hsn),
        items=len(items),
    )


def _apply_items(quote: CrmQuote, items: list[Any]) -> list[CrmQuoteItem]:
    """Copy the deal's items onto the quote and work out its GST."""
    assert quote.same_state is not None
    lines = [gst.Line(i.quantity, i.unit_price, i.discount_pct, i.gst_rate) for i in items]
    t = gst.totals(lines, quote.same_state)
    quote.taxable, quote.cgst, quote.sgst, quote.igst = (
        gst.rupees(t.taxable),
        gst.rupees(t.cgst),
        gst.rupees(t.sgst),
        gst.rupees(t.igst),
    )
    quote.total = gst.rupees(t.total)
    return [
        CrmQuoteItem(
            quote_id=quote.id,
            description=i.description,
            hsn=i.hsn,
            quantity=i.quantity,
            unit_price=i.unit_price,
            discount_pct=i.discount_pct,
            tax_pct=Decimal(i.gst_rate),
        )
        for i in items
    ]


async def _next_number(db: AsyncSession, tenant_id: int) -> str:
    # One number at a time per company, so two quotes never take the same one.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"quote-number:{tenant_id}"},
    )
    numbers = (
        await db.scalars(select(CrmQuote.number).where(CrmQuote.tenant_id == tenant_id))
    ).all()
    highest = max((int(n.split("-")[-1]) for n in numbers if n.split("-")[-1].isdigit()), default=0)
    return f"Q-{highest + 1:04d}"


async def create_quote(
    db: AsyncSession, actor: Actor, deal_id: int, data: schemas.QuoteCreateIn
) -> schemas.QuoteOut:
    tenant_id = actor.session.tenant_id
    deal = (await deals.get(db, actor, deal_id, lock=True))[0]
    if deal.stage in ("won", "lost"):
        raise ApiError("deal_closed", "This deal is closed. Reopen it to quote again.", 409)
    items = await deal_items.items_of(db, tenant_id, deal_id)
    if not items:
        raise ApiError("quote_needs_items", "Add what you are quoting for on the deal's Pricing tab first.", 422)
    same = data.sameState
    if same is None:
        same = (await setup(db, actor, deal_id)).sameState
    if same is None:
        raise ApiError(
            "place_of_supply_needed",
            "Say whether the customer is in your state (CGST + SGST) or another (IGST).",
            422,
        )
    quote = CrmQuote(
        tenant_id=tenant_id,
        deal_id=deal_id,
        number=await _next_number(db, tenant_id),
        valid_until=data.validUntil,
        notes=data.notes.strip(),
        same_state=same,
        created_by=actor.user.id,
    )
    db.add(quote)
    await db.flush()
    db.add_all(_apply_items(quote, items))
    await db.flush()
    record(
        db,
        "quote.created",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "quote_id": quote.id,
            "deal_id": deal_id,
            "number": quote.number,
            "total": _money(quote.total),
        },
    )
    return (await _outputs(db, [quote]))[0]


async def update_quote_status(
    db: AsyncSession, actor: Actor, quote_id: int, data: schemas.QuoteStatusUpdate
) -> schemas.QuoteOut:
    tenant_id = actor.session.tenant_id
    quote = await _visible(db, actor, quote_id, lock=True)
    if data.status == quote.status:
        return (await _outputs(db, [quote]))[0]
    if data.status not in NEXT[quote.status]:
        raise ApiError(
            "invalid_quote_status",
            f"A {quote.status} quote cannot be marked {data.status}."
            + (" Revise it to make a new version." if quote.status != "accepted" else ""),
            409,
        )
    ts: datetime = now()
    if data.status == "accepted":
        deal, *_ = await deals.get(db, actor, quote.deal_id, lock=True)
        if deal.stage == "lost":
            raise ApiError("deal_lost", "This deal is lost. Reopen it before accepting.", 409)
        other = await db.scalar(
            select(CrmQuote.number).where(
                CrmQuote.tenant_id == tenant_id,
                CrmQuote.deal_id == quote.deal_id,
                CrmQuote.status == "accepted",
            )
        )
        if other is not None:
            raise ApiError(
                "quote_already_accepted", f"Quote {other} is already accepted for this deal.", 409
            )
        quote.status, quote.accepted_at = "accepted", ts
        await db.flush()
        # The customer said yes: the deal is won at the quote's value (before GST).
        await deals.update(
            db,
            actor,
            deal.id,
            schemas.DealUpdate(
                name=deal.name,
                amount=quote.taxable,
                stage="won",
                expectedCloseAt=deal.expected_close_at,
                version=deal.version,
            ),
            amount_from_quote=True,
        )
    else:
        quote.status = data.status
        if data.status == "sent":
            quote.sent_at = ts
    quote.updated_at = ts
    await db.flush()
    record(
        db,
        "quote.status_changed",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "quote_id": quote.id,
            "deal_id": quote.deal_id,
            "number": quote.number,
            "status": data.status,
        },
    )
    return (await _outputs(db, [quote]))[0]


async def revise_quote(
    db: AsyncSession, actor: Actor, quote_id: int, data: schemas.QuoteReviseIn
) -> schemas.QuoteOut:
    tenant_id = actor.session.tenant_id
    quote = await _visible(db, actor, quote_id, lock=True)
    if quote.status == "accepted":
        raise ApiError("invalid_state", "An accepted quote is final.", 409)
    deal = (await deals.get(db, actor, quote.deal_id, lock=True))[0]
    if deal.stage in ("won", "lost"):
        raise ApiError("deal_closed", "This deal is closed. Reopen it to revise its quote.", 409)
    items = await deal_items.items_of(db, tenant_id, quote.deal_id)
    if not items:
        raise ApiError("quote_needs_items", "The deal has no pricing lines to quote.", 422)
    old_items = (
        await db.scalars(
            select(CrmQuoteItem).where(CrmQuoteItem.quote_id == quote.id).order_by(CrmQuoteItem.id)
        )
    ).all()
    db.add(
        CrmQuoteVersion(
            tenant_id=tenant_id,
            quote_id=quote.id,
            version=quote.version or 1,
            snapshot={
                "version": quote.version or 1,
                "status": quote.status,
                "notes": quote.notes,
                "validUntil": quote.valid_until.isoformat() if quote.valid_until else None,
                "sameState": quote.same_state,
                "taxable": _money(quote.taxable),
                "cgst": _money(quote.cgst),
                "sgst": _money(quote.sgst),
                "igst": _money(quote.igst),
                "total": _money(quote.total),
                "items": [
                    {
                        "description": qi.description,
                        "hsn": qi.hsn,
                        "quantity": format(qi.quantity, ".2f"),
                        "unitPrice": format(qi.unit_price, ".2f"),
                        "discountPct": format(qi.discount_pct, ".2f"),
                        "taxPct": format(qi.tax_pct, ".2f"),
                    }
                    for qi in old_items
                ],
            },
            created_by=actor.user.id,
        )
    )
    for qi in old_items:
        await db.delete(qi)
    await db.flush()
    quote.version = (quote.version or 1) + 1
    quote.status, quote.sent_at = "draft", None
    if quote.same_state is None:
        quote.same_state = (await setup(db, actor, quote.deal_id)).sameState
        if quote.same_state is None:
            raise ApiError(
                "place_of_supply_needed",
                "Say whether the customer is in your state (CGST + SGST) or another (IGST).",
                422,
            )
    if data.notes:
        quote.notes = data.notes.strip()
    if data.validUntil is not None:
        quote.valid_until = data.validUntil
    db.add_all(_apply_items(quote, items))
    quote.updated_at = now()
    await db.flush()
    record(
        db,
        "quote.revised",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "quote_id": quote.id,
            "deal_id": quote.deal_id,
            "number": quote.number,
            "version": quote.version,
        },
    )
    return (await _outputs(db, [quote]))[0]


async def list_versions(
    db: AsyncSession, actor: Actor, quote_id: int
) -> list[schemas.QuoteVersionOut]:
    await _visible(db, actor, quote_id)
    versions = (
        await db.scalars(
            select(CrmQuoteVersion)
            .where(CrmQuoteVersion.quote_id == quote_id)
            .order_by(CrmQuoteVersion.version.desc())
        )
    ).all()
    return [
        schemas.QuoteVersionOut(
            id=str(v.id),
            quoteId=str(v.quote_id),
            version=v.version,
            snapshot=v.snapshot,
            createdBy=str(v.created_by) if v.created_by else None,
            createdAt=v.created_at,
        )
        for v in versions
    ]


async def document(db: AsyncSession, actor: Actor, quote_id: int) -> schemas.QuoteDocument:
    """The quote with the seller's and buyer's details, only as they were recorded."""
    from janus_api.org import overview as org
    from janus_api.portfolio import overview as portfolio

    quote = await _visible(db, actor, quote_id)
    out = (await _outputs(db, [quote]))[0]
    tenant_id = actor.session.tenant_id
    seller = await portfolio.seller(db, tenant_id)
    company = await org.company(db, tenant_id)
    _deal, _lead, contact, _owner = await deals.get(db, actor, quote.deal_id)
    account = await db.get(CrmAccount, contact.account_id) if contact.account_id else None
    buyer_gstin, buyer_state = await _buyer(db, contact)
    seller_code = gst.state_code(seller.gstin, seller.state)
    buyer_code = gst.state_code(buyer_gstin, buyer_state)
    return schemas.QuoteDocument(
        quote=out,
        seller=schemas.QuoteParty(
            name=seller.legal_name or (company.name if company else None),
            gstin=seller.gstin,
            address=", ".join(p for p in (seller.address, seller.city) if p) or None,
            state=gst.STATES.get(seller_code or "") or seller.state,
            stateCode=seller_code,
            email=seller.email,
            phone=seller.phone,
        ),
        buyer=schemas.QuoteParty(
            name=contact.name or None,
            company=(account.name if account else contact.company) or None,
            gstin=buyer_gstin,
            state=gst.STATES.get(buyer_code or "") or buyer_state,
            stateCode=buyer_code,
            email=contact.email,
            phone=contact.phone_e164,
        ),
    )
