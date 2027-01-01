"""Quotes: a priced offer to the customer, with GST, made from the deal's pricing and then edited
on the quote itself.

- Only people who may see the deal see or change its quotes.
- Lines are held in paise with unit and HSN/SAC; a quote-level discount is shared across the item
  lines before tax; freight and other charges are taxed lines. GST follows core/gst.py, the same
  maths Finance uses, so an invoice raised from a quote equals it to the paisa.
- A quote moves draft -> sent -> accepted / rejected / expired (a draft may be accepted or
  rejected by hand: many customers say yes on WhatsApp, and that is recorded with how). Accepted
  wins the deal at the quote's taxable value; only one quote per deal can be accepted. Reopening
  the deal cancels its accepted quote, or is refused while an invoice stands.
- Send and accept are refused while a line lacks HSN/SAC (when the company is GST-registered),
  while a discount above the company's limit is not approved, or after the validity date.
- Every sent version is frozen with its document and hash (crm/quotes_doc.py).
- Finance raises the invoice from an accepted quote (finance/records.py), once per quote.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo

from sqlalchemy import Select, and_, func, inspect, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import Session, User
from janus_api.auth.service import Actor
from janus_api.core import gst
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import crm_access, deal_items, deals, price_books, schemas
from janus_api.crm import quote_schemas as qs
from janus_api.crm.field_security import current, kept_among, kept_text, text_like
from janus_api.crm.models import Contact, CrmAccount, CrmProduct, Deal, Lead
from janus_api.crm.quote_models import (
    CrmQuote,
    CrmQuoteEvent,
    CrmQuoteItem,
    CrmQuoteSeries,
    CrmQuoteSettings,
    CrmQuoteVersion,
)

IST = ZoneInfo("Asia/Kolkata")
OPEN = ("draft", "sent")
PAGE = 50


def today() -> date:
    return now().astimezone(IST).date()


def fy_label(day: date) -> str:
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def _pct(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), ".2f")


# ---------------------------------------------------------------------------------------------
# Settings, events, numbering
# ---------------------------------------------------------------------------------------------


async def settings_of(db: AsyncSession, tenant_id: int) -> CrmQuoteSettings:
    row = await db.get(CrmQuoteSettings, tenant_id)
    if row is not None:
        return row
    return CrmQuoteSettings(
        tenant_id=tenant_id,
        prefix="QT",
        fy_series=True,
        default_validity_days=15,
        default_terms="",
        default_payment_terms="",
        default_delivery_terms="",
        reminders_on=True,
        remind_days_before=3,
    )


def event(
    db: AsyncSession,
    quote: CrmQuote,
    kind: str,
    *,
    user_id: int | None = None,
    label: str | None = None,
    channel: str | None = None,
    message_id: int | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        CrmQuoteEvent(
            tenant_id=quote.tenant_id,
            quote_id=quote.id,
            version=quote.version or 1,
            kind=kind,
            channel=channel,
            message_id=message_id,
            actor_user_id=user_id,
            actor_label=label,
            ip=ip,
            user_agent=(user_agent or "")[:512] or None,
            details=details or {},
        )
    )


def _audit(
    db: AsyncSession, quote: CrmQuote, action: str, user_id: int | None, **extra: Any
) -> None:
    record(
        db,
        action,
        user_id=user_id,
        tenant_id=quote.tenant_id,
        details={
            "quote_id": quote.id,
            "deal_id": quote.deal_id,
            "number": quote.number,
            "version": quote.version or 1,
            **{k: v for k, v in extra.items() if isinstance(v, str | int | bool)},
        },
    )


async def enqueue(db: AsyncSession, quote: CrmQuote, name: str) -> None:
    """Starts the company's workflows for this quote event (Automations)."""
    from janus_api.business.engine import enqueue_event

    lead_id = await db.scalar(
        select(Deal.lead_id).where(Deal.tenant_id == quote.tenant_id, Deal.id == quote.deal_id)
    )
    ref = {"quote_id": quote.id, "deal_id": quote.deal_id}
    if lead_id:
        ref["lead_id"] = int(lead_id)
    await enqueue_event(db, quote.tenant_id, name, ref)


async def next_number(db: AsyncSession, tenant_id: int, settings: CrmQuoteSettings) -> str:
    """The next number in the company's series, one at a time per company so two quotes never
    take the same one: QT/25-26/0007 with a financial-year series, else QT-0007."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"quote-number:{tenant_id}"},
    )
    prefix = (settings.prefix or "QT").upper()
    series = f"{prefix}/{fy_label(today())}" if settings.fy_series else prefix
    sep = "/" if settings.fy_series else "-"
    row = await db.scalar(
        select(CrmQuoteSeries)
        .where(CrmQuoteSeries.tenant_id == tenant_id, CrmQuoteSeries.series == series)
        .with_for_update()
    )
    if row is None:
        # Carry on after numbers already in this series (for example older Q-0001 quotes).
        taken = (
            await db.scalars(
                select(CrmQuote.number).where(
                    CrmQuote.tenant_id == tenant_id, CrmQuote.number.like(f"{series}{sep}%")
                )
            )
        ).all()
        highest = max(
            (int(n[len(series) + 1 :]) for n in taken if n[len(series) + 1 :].isdigit()), default=0
        )
        row = CrmQuoteSeries(tenant_id=tenant_id, series=series, next_value=highest + 1)
        db.add(row)
    value = row.next_value
    row.next_value = value + 1
    await db.flush()
    return f"{series}{sep}{value:04d}"


async def preview_number(db: AsyncSession, tenant_id: int, settings: CrmQuoteSettings) -> str:
    prefix = (settings.prefix or "QT").upper()
    series = f"{prefix}/{fy_label(today())}" if settings.fy_series else prefix
    sep = "/" if settings.fy_series else "-"
    value = await db.scalar(
        select(CrmQuoteSeries.next_value).where(
            CrmQuoteSeries.tenant_id == tenant_id, CrmQuoteSeries.series == series
        )
    )
    return f"{series}{sep}{(value or 1):04d}"


def filename(quote: CrmQuote, version: int | None = None) -> str:
    v = version or quote.version or 1
    base = quote.number.replace("/", "-")
    return f"{base}{f'-R{v}' if v > 1 else ''}.pdf"


# ---------------------------------------------------------------------------------------------
# Parties, place of supply, pricing
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SellerInfo:
    gstin: str | None
    state_code: str | None
    state: str | None


async def seller_info(db: AsyncSession, tenant_id: int) -> SellerInfo:
    from janus_api.portfolio import overview as portfolio

    seller = await portfolio.seller(db, tenant_id)
    code = gst.state_code(seller.gstin, seller.state)
    return SellerInfo(seller.gstin, code, gst.STATES.get(code or "") or seller.state)


async def _buyer(db: AsyncSession, contact: Contact) -> tuple[str | None, str | None]:
    """The customer's GSTIN and state: their company's for a person in one (the only GST
    profile it has), else an individual customer's own."""
    if contact.account_id is not None:
        account = await db.get(CrmAccount, contact.account_id)
        if account is not None:
            return account.gstin, account.place_of_supply
    return contact.gstin, contact.place_of_supply


async def bill_to_for(db: AsyncSession, contact: Contact) -> dict[str, Any]:
    account = await db.get(CrmAccount, contact.account_id) if contact.account_id else None
    gstin, state = await _buyer(db, contact)
    code = gst.state_code(gstin, state)
    return {
        "name": contact.name or "",
        "company": (account.name if account else contact.company) or "",
        "address": "",
        "city": "",
        "state": gst.STATES.get(code or "") or (state or ""),
        "stateCode": code,
        "pin": "",
        "gstin": (gstin or "").strip().upper(),
        "email": contact.email or "",
        "phone": contact.phone_e164 or "",
    }


def _party(data: qs.PartyIn | None) -> dict[str, Any] | None:
    if data is None:
        return None
    out = data.model_dump()
    out["gstin"] = (out["gstin"] or "").upper()
    code = gst.state_code(out["gstin"] or None, out["state"] or None)
    out["stateCode"] = code
    if code and not out["state"]:
        out["state"] = gst.STATES[code]
    return out


def place_of_supply(bill_to: dict[str, Any], ship_to: dict[str, Any] | None) -> str | None:
    """From the buyer's GSTIN, else the shipping state, else the buyer's state."""
    gstin = (bill_to.get("gstin") or "").strip()
    if len(gstin) >= 2 and gstin[:2] in gst.STATES:
        return gstin[:2]
    if ship_to and ship_to.get("stateCode"):
        return str(ship_to["stateCode"])
    return bill_to.get("stateCode") or None


def _decide_state(
    quote: CrmQuote, seller: SellerInfo, chosen: bool | None, *, keep_chosen: bool = True
) -> None:
    computed = gst.same_state(seller.state_code, quote.pos_state_code)
    if quote.supply_type in ("sez_with_tax", "sez_lut", "export_with_tax", "export_lut"):
        quote.same_state = False if computed is None else computed
        return
    if computed is not None:
        quote.same_state = computed
    elif chosen is not None:
        quote.same_state = chosen
    elif not keep_chosen or quote.same_state is None:
        raise ApiError(
            "place_of_supply_needed",
            "Say whether the customer is in your state (CGST + SGST) or another (IGST).",
            422,
        )


def price(quote: CrmQuote, rows: list[CrmQuoteItem]) -> None:
    """Works out every line's and the quote's figures, and the discount measures."""
    how = gst.mode(quote.supply_type, bool(quote.same_state))
    priced = gst.price_lines(
        [(r.kind, r.quantity, r.unit_price_paise, r.discount_kind, r.discount_value) for r in rows],
        quote.quote_discount_paise,
    )
    taxes, totals = gst.totals(
        [(p.taxable, r.tax_pct) for p, r in zip(priced, rows, strict=True)], how
    )
    item_gross = item_own = item_taxable = 0
    worst = Decimal(0)
    for r, p, t in zip(rows, priced, taxes, strict=True):
        r.gross_paise, r.discount_paise = p.gross, p.line_discount + p.quote_discount
        r.taxable_paise, r.cgst_paise, r.sgst_paise, r.igst_paise = (
            t.taxable,
            t.cgst,
            t.sgst,
            t.igst,
        )
        r.unit_price = gst.rupees(r.unit_price_paise)
        r.discount_pct = (
            min(r.discount_value, Decimal(100))
            if r.discount_kind == "pct"
            else (Decimal(p.line_discount * 100) / p.gross if p.gross else Decimal(0)).quantize(
                Decimal("0.01")
            )
        )
        if r.kind == "item":
            item_gross += p.gross
            item_own += p.line_discount
            item_taxable += t.taxable
            if p.gross:
                worst = max(worst, Decimal(p.line_discount * 100) / p.gross)
            # Selling below the price book's price is a discount too, measured from the book.
            if r.list_price_paise:
                at_list = gst.gross(r.quantity, r.list_price_paise)
                if at_list > 0:
                    worst = max(
                        worst, Decimal((at_list - p.gross + p.line_discount) * 100) / at_list
                    )
    if item_gross:
        worst = max(worst, Decimal(quote.quote_discount_paise * 100) / item_gross)
    quote.max_discount_pct = worst.quantize(Decimal("0.01"))
    quote.blended_discount_pct = (
        (Decimal(item_gross - item_taxable) * 100 / item_gross).quantize(Decimal("0.01"))
        if item_gross
        else Decimal(0)
    )
    quote.gross_paise = sum(r.gross_paise for r in rows)
    quote.taxable_paise, quote.cgst_paise = totals.taxable, totals.cgst
    quote.sgst_paise, quote.igst_paise = totals.sgst, totals.igst
    quote.total_paise = totals.total
    quote.taxable, quote.cgst, quote.sgst, quote.igst = (
        gst.rupees(totals.taxable),
        gst.rupees(totals.cgst),
        gst.rupees(totals.sgst),
        gst.rupees(totals.igst),
    )
    quote.total = gst.rupees(totals.total)


def pricing_hash(quote: CrmQuote, rows: list[CrmQuoteItem]) -> str:
    """What an approval was given for: the lines' prices and discounts. Editing them resets it."""
    body = [
        [
            r.kind,
            str(r.quantity),
            r.unit_price_paise,
            r.discount_kind,
            str(r.discount_value),
            str(r.tax_pct),
            r.list_price_paise,
        ]
        for r in rows
    ]
    blob = json.dumps({"lines": body, "discount": quote.quote_discount_paise}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


async def discount_limit(
    db: AsyncSession, quote: CrmQuote, settings: CrmQuoteSettings
) -> Decimal | None:
    """The quote owner's role limit (Quote settings, Discount limits), else the company's."""
    return await price_books.limit_for(db, quote, settings.approval_above_pct)


def refresh_approval(quote: CrmQuote, rows: list[CrmQuoteItem], limit: Decimal | None) -> None:
    if limit is None or quote.max_discount_pct <= limit:
        quote.approval_state = "not_needed"
        return
    same = quote.approval_for_hash == pricing_hash(quote, rows)
    if quote.approval_state in ("approved", "pending", "rejected") and same:
        return
    quote.approval_state = "required"
    quote.approved_by = quote.approved_at = None


async def lines_of(db: AsyncSession, quote: CrmQuote) -> list[CrmQuoteItem]:
    return list(
        (
            await db.scalars(
                select(CrmQuoteItem)
                .where(CrmQuoteItem.tenant_id == quote.tenant_id, CrmQuoteItem.quote_id == quote.id)
                .order_by(CrmQuoteItem.position, CrmQuoteItem.id)
            )
        ).all()
    )


def _rows_from_deal(quote: CrmQuote, items: list[Any]) -> list[CrmQuoteItem]:
    return [
        CrmQuoteItem(
            tenant_id=quote.tenant_id,
            quote_id=quote.id,
            position=n,
            kind="item",
            product_id=i.product_id,
            description=(i.description or "Item")[:500],
            details="",
            hsn=i.hsn,
            unit=i.unit,
            quantity=i.quantity,
            unit_price_paise=gst.to_paise(i.unit_price),
            discount_kind="pct",
            discount_value=i.discount_pct,
            tax_pct=Decimal(i.gst_rate),
            # A line the deal priced from a book keeps the deal's price (measured from the book).
            list_price_paise=i.list_price_paise,
            price_book_id=i.price_book_id,
        )
        for n, i in enumerate(items)
    ]


def _copy_rows(quote: CrmQuote, rows: list[CrmQuoteItem]) -> list[CrmQuoteItem]:
    return [
        CrmQuoteItem(
            tenant_id=quote.tenant_id,
            quote_id=quote.id,
            position=r.position,
            kind=r.kind,
            product_id=r.product_id,
            description=r.description,
            details=r.details,
            hsn=r.hsn,
            unit=r.unit,
            quantity=r.quantity,
            unit_price_paise=r.unit_price_paise,
            discount_kind=r.discount_kind,
            discount_value=r.discount_value,
            tax_pct=r.tax_pct,
            list_price_paise=r.list_price_paise,
            price_book_id=r.price_book_id,
        )
        for r in rows
    ]


# ---------------------------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------------------------


def missing_hsn(rows: list[CrmQuoteItem]) -> list[int]:
    return [n for n, r in enumerate(rows, 1) if not r.hsn]


def _lines_text(numbers: list[int]) -> str:
    joined = ", ".join(str(n) for n in numbers)
    return f"Line {joined} needs" if len(numbers) == 1 else f"Lines {joined} need"


def blockers(
    quote: CrmQuote, rows: list[CrmQuoteItem], seller_registered: bool, deal_stage: str | None
) -> list[qs.Blocker]:
    """Why this quote cannot be sent or accepted now."""
    out: list[qs.Blocker] = []
    if deal_stage in ("won", "lost") and quote.status in OPEN:
        out.append(
            qs.Blocker(
                code="deal_closed",
                message="The deal is won. Record whether the customer accepted this quote."
                if deal_stage == "won"
                else "The deal is lost. Record that the customer declined, or cancel it.",
            )
        )
    gaps = missing_hsn(rows)
    if gaps and seller_registered:
        out.append(qs.Blocker(code="hsn_missing", message=f"{_lines_text(gaps)} an HSN/SAC code."))
    if quote.approval_state in ("required", "pending", "rejected"):
        message = {
            "required": f"Needs approval: the discount ({_pct(quote.max_discount_pct)}%) is above"
            " the company's limit.",
            "pending": "Waiting for discount approval.",
            "rejected": "The discount was not approved. Change it, then ask again.",
        }[quote.approval_state]
        out.append(qs.Blocker(code="approval_needed", message=message))
    if quote.valid_until is not None and quote.valid_until < today():
        out.append(
            qs.Blocker(
                code="quote_expired",
                message="The validity date has passed. "
                + (
                    "Change the valid-until date."
                    if quote.status == "draft"
                    else "Revise to extend validity."
                ),
            )
        )
    if not rows:
        out.append(qs.Blocker(code="quote_needs_items", message="Add at least one line."))
    return out


def actions(
    quote: CrmQuote,
    perms: list[str],
    user_id: int | None,
    deal_stage: str | None,
    has_invoice: bool,
    rows: list[CrmQuoteItem],
) -> list[str]:
    writer = "leads:write" in perms
    open_deal = deal_stage not in ("won", "lost")
    out: list[str] = []
    s = quote.status
    if writer and open_deal:
        if s == "draft":
            out += ["edit", "refresh", "send", "mark_sent"]
        if s == "sent":
            out += ["send"]
        if s in OPEN:
            out += ["accept", "decline", "cancel"]
        if s in ("sent", "rejected", "expired"):
            out.append("revise")
        out.append("duplicate")
        if s == "draft" and quote.approval_state in ("required", "rejected"):
            out.append("request_approval")
    elif writer and s in OPEN:
        # The deal was decided on its own: its offer still needs an answer, so it never stays Sent.
        out += ["accept", "decline", "cancel"] if deal_stage == "won" else ["decline", "cancel"]
    if (
        quote.approval_state == "pending"
        and "quotes:approve" in perms
        and user_id is not None
        and user_id != quote.owner_id
        and s == "draft"
    ):
        out += ["approve", "reject_approval"]
    if (
        s == "accepted"
        and missing_hsn(rows)
        and ("billing:manage" in perms or "quotes:approve" in perms)
    ):
        out.append("fix_hsn")
    if s == "accepted" and "billing:manage" in perms and not has_invoice and not missing_hsn(rows):
        out.append("invoice")
    if s == "sent" and writer:
        out.append("reminders")
    return out


def line_out(r: CrmQuoteItem) -> qs.QuoteLineOut:
    return qs.QuoteLineOut(
        id=str(r.id),
        position=r.position,
        kind=r.kind,
        productId=str(r.product_id) if r.product_id else None,
        description=r.description,
        details=r.details or "",
        hsn=r.hsn,
        unit=r.unit,
        quantity=format(r.quantity.normalize(), "f")
        if r.quantity == r.quantity.to_integral()
        else format(r.quantity, "f").rstrip("0"),
        unitPrice=gst.money(r.unit_price_paise),
        discountKind=r.discount_kind,
        discountValue=format(r.discount_value, ".2f"),
        gstRate=format(r.tax_pct, ".2f"),
        gross=gst.money(r.gross_paise),
        discount=gst.money(r.discount_paise),
        taxable=gst.money(r.taxable_paise),
        cgst=gst.money(r.cgst_paise),
        sgst=gst.money(r.sgst_paise),
        igst=gst.money(r.igst_paise),
        lineTotal=gst.money(r.taxable_paise),
        taxPct=format(r.tax_pct, ".2f"),
        listPrice=gst.money(r.list_price_paise) if r.list_price_paise is not None else None,
        priceBookId=str(r.price_book_id) if r.price_book_id else None,
    )


def tax_summary(rows: list[CrmQuoteItem]) -> list[qs.RateRowOut]:
    acc: dict[Decimal, list[int]] = {}
    for r in rows:
        a = acc.setdefault(r.tax_pct.normalize(), [0, 0, 0, 0])
        a[0] += r.taxable_paise
        a[1] += r.cgst_paise
        a[2] += r.sgst_paise
        a[3] += r.igst_paise
    return [
        qs.RateRowOut(
            rate=format(rate, "f"),
            taxable=gst.money(v[0]),
            cgst=gst.money(v[1]),
            sgst=gst.money(v[2]),
            igst=gst.money(v[3]),
        )
        for rate, v in sorted(acc.items())
    ]


def _party_out(data: dict[str, Any] | None) -> qs.PartyOut | None:
    if data is None:
        return None
    return qs.PartyOut(
        **{
            k: (v if v is not None or k == "stateCode" else "")
            for k, v in data.items()
            if k in qs.PartyOut.model_fields
        }
    )


async def outputs(
    db: AsyncSession, quotes: list[CrmQuote], actor: Actor | None = None
) -> list[qs.QuoteOut]:
    from janus_api.finance import overview as finance
    from janus_api.whatsapp.models import Message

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
            select(CrmQuoteItem)
            .where(CrmQuoteItem.tenant_id == tenant_id, CrmQuoteItem.quote_id.in_(ids))
            .order_by(CrmQuoteItem.position, CrmQuoteItem.id)
        )
    ).all():
        items.setdefault(qi.quote_id, []).append(qi)
    labels = {
        int(r.id): (r.name, r.stage, r.customer, r.company)
        for r in await db.execute(
            select(
                Deal.id,
                Deal.name,
                Deal.stage,
                Contact.name.label("customer"),
                Contact.company.label("company"),
            )
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(Deal.tenant_id == tenant_id, Deal.id.in_({q.deal_id for q in quotes}))
        )
    }
    people = {
        q_id
        for q in quotes
        for q_id in (q.created_by, q.owner_id, q.approval_requested_by, q.approved_by)
        if q_id
    }
    names = (
        {
            int(u.id): u.name
            for u in (await db.scalars(select(User).where(User.id.in_(people)))).all()
        }
        if people
        else {}
    )
    invoices = await finance.invoices_for_quotes(db, tenant_id, {q.id: q.deal_id for q in quotes})
    # The last message each quote went out in, for delivered / read.
    sent_ids = {
        int(r.quote_id): int(r.message_id)
        for r in await db.execute(
            select(CrmQuoteEvent.quote_id, func.max(CrmQuoteEvent.message_id).label("message_id"))
            .where(
                CrmQuoteEvent.tenant_id == tenant_id,
                CrmQuoteEvent.quote_id.in_(ids),
                CrmQuoteEvent.kind == "sent",
                CrmQuoteEvent.message_id.is_not(None),
            )
            .group_by(CrmQuoteEvent.quote_id)
        )
    }
    delivery = (
        {
            int(m.id): m.status
            for m in await db.execute(
                select(Message.id, Message.status).where(Message.id.in_(set(sent_ids.values())))
            )
        }
        if sent_ids
        else {}
    )
    seller = await seller_info(db, tenant_id)
    # A sent version keeps the place-of-supply words it was issued with, as its document does;
    # a draft follows today's company profile.
    issued_basis: dict[tuple[int, int], str] = {
        (int(quote_id), int(version)): basis or ""
        for quote_id, version, basis in await db.execute(
            select(
                CrmQuoteVersion.quote_id,
                CrmQuoteVersion.version,
                CrmQuoteVersion.document["gstBasis"].astext,
            ).where(
                CrmQuoteVersion.tenant_id == tenant_id,
                CrmQuoteVersion.quote_id.in_([q.id for q in quotes]),
                CrmQuoteVersion.sha256.is_not(None),
            )
        )
    }
    settings = await settings_of(db, tenant_id)
    limits = await price_books.limits_for(
        db,
        tenant_id,
        {int(q.owner_id or q.created_by or 0) for q in quotes},
        settings.approval_above_pct,
    )
    perms = actor.permissions if actor else []
    me = actor.user.id if actor else None
    out = []
    for q in quotes:
        deal_name, stage, customer, company = labels.get(q.deal_id, (None, None, None, None))
        invoice = invoices.get(q.id)
        rows = items.get(q.id, [])
        pos = q.pos_state_code
        out.append(
            qs.QuoteOut(
                id=str(q.id),
                dealId=str(q.deal_id),
                number=q.number,
                version=q.version or 1,
                status=q.status,
                title=q.title or "",
                validUntil=q.valid_until,
                issuedOn=q.issued_on,
                notes=q.notes,
                terms=q.terms or "",
                paymentTerms=q.payment_terms or "",
                deliveryTerms=q.delivery_terms or "",
                sameState=q.same_state,
                supplyType=q.supply_type,
                posStateCode=pos,
                posLabel=gst.state_label(pos),
                gstBasis=issued_basis.get((q.id, q.version or 1))
                or (
                    gst.basis(q.supply_type, bool(q.same_state), seller.state)
                    if q.same_state is not None
                    else ""
                ),
                billTo=_party_out(q.bill_to or {}) or qs.PartyOut(),
                shipTo=_party_out(q.ship_to),
                gross=gst.money(q.gross_paise),
                quoteDiscount=gst.money(q.quote_discount_paise),
                discount=gst.money(q.gross_paise - q.taxable_paise),
                taxable=gst.money(q.taxable_paise),
                cgst=gst.money(q.cgst_paise),
                sgst=gst.money(q.sgst_paise),
                igst=gst.money(q.igst_paise),
                total=gst.money(q.total_paise),
                taxSummary=tax_summary(rows),
                maxDiscountPct=_pct(q.max_discount_pct),
                blendedDiscountPct=_pct(q.blended_discount_pct),
                approval=qs.ApprovalOut(
                    state=q.approval_state,
                    limitPct=_pct(limit)
                    if (limit := limits.get(int(q.owner_id or q.created_by or 0))) is not None
                    else None,
                    requestedByName=names.get(q.approval_requested_by or 0),
                    requestedAt=q.approval_requested_at,
                    decidedByName=names.get(q.approved_by or 0),
                    decidedAt=q.approved_at,
                    note=q.approval_note,
                ),
                dealName=deal_name,
                dealStage=stage,
                customerName=customer,
                customerCompany=(q.bill_to or {}).get("company") or company or None,
                ownerId=str(q.owner_id) if q.owner_id else None,
                ownerName=names.get(q.owner_id or 0),
                sentAt=q.sent_at,
                sentChannel=q.sent_channel,
                delivery=delivery.get(sent_ids.get(q.id, 0)),
                viewCount=q.view_count or 0,
                firstViewedAt=q.first_viewed_at,
                lastViewedAt=q.last_viewed_at,
                acceptedAt=q.accepted_at,
                acceptedVia=q.accepted_via,
                acceptedByName=q.accepted_by_name,
                acceptanceIp=q.acceptance_ip,
                acceptedVersion=q.accepted_version,
                declinedAt=q.declined_at,
                declineReason=q.decline_reason,
                cancelledAt=q.cancelled_at,
                cancelReason=q.cancel_reason,
                expiredAt=q.expired_at,
                remindersPaused=q.reminders_paused,
                remindersSent=q.reminders_sent or 0,
                invoiceId=str(invoice[0]) if invoice else None,
                invoiceNumber=invoice[1] if invoice else None,
                createdBy=str(q.created_by) if q.created_by else None,
                createdByName=names.get(q.created_by or 0),
                items=[line_out(r) for r in rows],
                lockVersion=q.lock_version or 1,
                allowedActions=actions(q, perms, me, stage, invoice is not None, rows),
                blockers=blockers(q, rows, bool(seller.gstin), stage),
                createdAt=q.created_at,
                updatedAt=q.updated_at,
            )
        )
    return out


async def one(db: AsyncSession, quote: CrmQuote, actor: Actor | None = None) -> qs.QuoteOut:
    return (await outputs(db, [quote], actor))[0]


# ---------------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------------


async def _scoped(db: AsyncSession, actor: Actor) -> Select[tuple[CrmQuote]]:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    return select(CrmQuote).where(
        CrmQuote.tenant_id == actor.session.tenant_id,
        CrmQuote.deal_id.in_(select(Deal.id).where(*scope.deals())),
    )


async def visible(db: AsyncSession, actor: Actor, quote_id: int, *, lock: bool = False) -> CrmQuote:
    query = (await _scoped(db, actor)).where(CrmQuote.id == quote_id)
    if lock:
        query = query.with_for_update(of=CrmQuote)
    quote = await db.scalar(query)
    if quote is None:
        raise ApiError("not_found", "Quote not found.", 404)
    return quote


@dataclass
class ListFilters:
    deal_id: int | None = None
    status: str | None = None
    q: str = ""
    owner: str | None = None
    awaiting_me: bool = False
    viewed_unanswered: bool = False
    expiring_days: int | None = None
    limit: int = PAGE
    cursor: int = 0


async def list_quotes(db: AsyncSession, actor: Actor, f: ListFilters) -> qs.QuotePage:
    query = await _scoped(db, actor)
    if f.deal_id is not None:
        await deals.get(db, actor, f.deal_id)
        query = query.where(CrmQuote.deal_id == f.deal_id)
    if f.status:
        query = query.where(CrmQuote.status == f.status)
    if f.owner == "me":
        query = query.where(CrmQuote.owner_id == actor.user.id)
    elif f.owner and f.owner.isdigit():
        query = query.where(CrmQuote.owner_id == int(f.owner))
    if f.awaiting_me:
        query = query.where(
            CrmQuote.approval_state == "pending",
            CrmQuote.owner_id.is_distinct_from(actor.user.id),
        )
        if "quotes:approve" not in actor.permissions:
            query = query.where(text("false"))
    if f.viewed_unanswered:
        query = query.where(CrmQuote.status == "sent", CrmQuote.view_count > 0)
    if f.expiring_days is not None:
        query = query.where(
            CrmQuote.status.in_(OPEN),
            CrmQuote.valid_until.is_not(None),
            CrmQuote.valid_until >= today(),
            CrmQuote.valid_until <= today() + timedelta(days=f.expiring_days),
        )
    term = " ".join(f.q.split())[:80]
    if term:
        like = f"%{term.replace('%', '').replace('_', '')}%"
        query = query.where(
            or_(
                CrmQuote.number.ilike(like),
                text_like(CrmQuote.title, like),
                text_like(CrmQuote.notes, like),
                text_like(CrmQuote.bill_to["company"].astext, like),
                text_like(CrmQuote.bill_to["name"].astext, like),
                CrmQuote.deal_id.in_(
                    select(Deal.id)
                    .join(Lead, and_(Lead.id == Deal.lead_id, Lead.tenant_id == Deal.tenant_id))
                    .join(
                        Contact,
                        and_(Contact.id == Lead.contact_id, Contact.tenant_id == Lead.tenant_id),
                    )
                    .where(
                        Deal.tenant_id == actor.session.tenant_id,
                        or_(
                            text_like(Deal.name, like),
                            text_like(Contact.name, like),
                            text_like(Contact.company, like),
                        ),
                    )
                ),
                CrmQuote.owner_id.in_(select(User.id).where(User.name.ilike(like))),
            )
        )
    total = await db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    limit = min(max(f.limit, 1), 100)
    rows = (
        await db.scalars(
            query.order_by(CrmQuote.created_at.desc(), CrmQuote.id.desc())
            .offset(max(f.cursor, 0))
            .limit(limit)
        )
    ).all()
    more = f.cursor + len(rows) < (total or 0)
    return qs.QuotePage(
        items=await outputs(db, list(rows), actor),
        total=int(total or 0),
        nextCursor=str(f.cursor + len(rows)) if more else None,
    )


async def summary(db: AsyncSession, actor: Actor) -> qs.QuoteSummary:
    """Counted on the latest quote of each deal, so a deal with three versions or three quotes is
    one open offer, not three."""
    base = (await _scoped(db, actor)).subquery()
    latest = (
        select(base)
        .distinct(base.c.deal_id)
        .order_by(base.c.deal_id, base.c.created_at.desc(), base.c.id.desc())
        .subquery()
    )
    open_row = (
        await db.execute(
            select(func.count(), func.coalesce(func.sum(latest.c.total_paise), 0)).where(
                latest.c.status == "sent",
                latest.c.deal_id.in_(
                    select(Deal.id).where(
                        Deal.tenant_id == latest.c.tenant_id, Deal.stage.not_in(("won", "lost"))
                    )
                ),
            )
        )
    ).one()
    month_start = today().replace(day=1)
    start = datetime(month_start.year, month_start.month, 1, tzinfo=IST)
    accepted_row = (
        await db.execute(
            select(func.count(), func.coalesce(func.sum(base.c.total_paise), 0)).where(
                base.c.status == "accepted", base.c.accepted_at >= start
            )
        )
    ).one()
    since = now() - timedelta(days=90)
    decided = (
        await db.execute(
            select(base.c.status, func.count())
            .where(
                base.c.status.in_(("accepted", "rejected", "expired")),
                func.coalesce(
                    base.c.accepted_at, base.c.declined_at, base.c.expired_at, base.c.updated_at
                )
                >= since,
            )
            .group_by(base.c.status)
        )
    ).all()
    counts = {r[0]: int(r[1]) for r in decided}
    done = sum(counts.values())
    avg = await db.scalar(
        select(func.avg(func.extract("epoch", base.c.accepted_at - base.c.sent_at) / 86400)).where(
            base.c.status == "accepted", base.c.sent_at.is_not(None), base.c.accepted_at >= since
        )
    )
    awaiting = 0
    if "quotes:approve" in actor.permissions:
        awaiting = int(
            await db.scalar(
                select(func.count()).where(
                    base.c.approval_state == "pending",
                    base.c.owner_id.is_distinct_from(actor.user.id),
                )
            )
            or 0
        )
    expiring = await db.scalar(
        select(func.count()).where(
            base.c.status.in_(OPEN),
            base.c.valid_until >= today(),
            base.c.valid_until <= today() + timedelta(days=7),
        )
    )
    return qs.QuoteSummary(
        openCount=int(open_row[0]),
        openValue=gst.money(int(open_row[1])),
        acceptedThisMonthCount=int(accepted_row[0]),
        acceptedThisMonthValue=gst.money(int(accepted_row[1])),
        winRatePct=round(counts.get("accepted", 0) * 100 / done) if done else None,
        avgDaysToAccept=round(float(avg), 1) if avg is not None else None,
        awaitingMyApproval=awaiting,
        expiringSoon=int(expiring or 0),
    )


async def get_quote(db: AsyncSession, actor: Actor, quote_id: int) -> qs.QuoteOut:
    return await one(db, await visible(db, actor, quote_id), actor)


async def setup(db: AsyncSession, actor: Actor, deal_id: int) -> qs.QuoteSetup:
    _deal, _lead, contact, _owner = await deals.get(db, actor, deal_id)
    seller = await seller_info(db, actor.session.tenant_id)
    buyer_gstin, buyer_state = await _buyer(db, contact)
    buyer_code = gst.state_code(buyer_gstin, buyer_state)
    items = await deal_items.items_of(db, actor.session.tenant_id, deal_id)
    return qs.QuoteSetup(
        sameState=gst.same_state(seller.state_code, buyer_code),
        sellerGstin=seller.gstin,
        sellerState=seller.state,
        buyerGstin=buyer_gstin,
        buyerState=gst.STATES.get(buyer_code or "") or buyer_state,
        missingHsn=sum(1 for i in items if not i.hsn),
        items=len(items),
    )


# ---------------------------------------------------------------------------------------------
# Making and editing
# ---------------------------------------------------------------------------------------------


def _check_validity(day: date | None) -> None:
    if day is not None and day < today():
        raise ApiError("validity_in_past", "The valid-until date cannot be before today.", 422)


async def _open_deal(db: AsyncSession, actor: Actor, deal_id: int, verb: str) -> Deal:
    deal = (await deals.get(db, actor, deal_id, lock=True))[0]
    if deal.stage in ("won", "lost"):
        raise ApiError("deal_closed", f"This deal is closed. Reopen it to {verb}.", 409)
    return deal


async def create_quote(
    db: AsyncSession, actor: Actor, deal_id: int, data: qs.QuoteCreateIn
) -> qs.QuoteOut:
    tenant_id = actor.session.tenant_id
    deal, lead, contact, _owner = await deals.get(db, actor, deal_id, lock=True)
    if deal.stage in ("won", "lost"):
        raise ApiError("deal_closed", "This deal is closed. Reopen it to quote again.", 409)
    items = await deal_items.items_of(db, tenant_id, deal_id)
    if not items:
        raise ApiError(
            "quote_needs_items",
            "Add what you are quoting for on the deal's Pricing tab first.",
            422,
        )
    _check_validity(data.validUntil)
    settings = await settings_of(db, tenant_id)
    seller = await seller_info(db, tenant_id)
    bill_to = await bill_to_for(db, contact)
    quote = CrmQuote(
        tenant_id=tenant_id,
        deal_id=deal_id,
        number="",
        title=deal.name[:200],
        valid_until=data.validUntil or today() + timedelta(days=settings.default_validity_days),
        notes=data.notes.strip(),
        terms=settings.default_terms,
        payment_terms=settings.default_payment_terms,
        delivery_terms=settings.default_delivery_terms,
        supply_type=data.supplyType or ("b2b" if bill_to["gstin"] else "b2c"),
        bill_to=bill_to,
        ship_to=None,
        created_by=actor.user.id,
        # The deal's owner owns its quotes, whoever drafted one for them.
        owner_id=deal.owner_id or lead.owner_id or actor.user.id,
    )
    quote.pos_state_code = place_of_supply(bill_to, None)
    _decide_state(quote, seller, data.sameState, keep_chosen=False)
    quote.number = await next_number(db, tenant_id, settings)
    db.add(quote)
    await db.flush()
    rows = _rows_from_deal(quote, items)
    await price_books.apply_books(db, quote, rows, reprice=True, keep_booked=True)
    price(quote, rows)
    refresh_approval(quote, rows, await discount_limit(db, quote, settings))
    db.add_all(rows)
    await db.flush()
    event(
        db, quote, "created", user_id=actor.user.id, details={"total": gst.money(quote.total_paise)}
    )
    _audit(db, quote, "quote.created", actor.user.id, total=gst.money(quote.total_paise))
    return await one(db, quote, actor)


async def _line_rows(
    db: AsyncSession, quote: CrmQuote, lines: list[qs.QuoteLineIn]
) -> list[CrmQuoteItem]:
    product_ids = {
        int(line.productId) for line in lines if line.productId and line.productId.isdigit()
    }
    known = (
        set(
            (
                await db.scalars(
                    select(CrmProduct.id).where(
                        CrmProduct.tenant_id == quote.tenant_id, CrmProduct.id.in_(product_ids)
                    )
                )
            ).all()
        )
        if product_ids
        else set()
    )
    rows: list[CrmQuoteItem] = []
    for n, line in enumerate(lines):
        pid = int(line.productId) if line.productId and line.productId.isdigit() else None
        if line.productId and pid not in known:
            raise ApiError("not_found", f"The product on line {n + 1} was not found.", 404)
        if line.discountKind == "pct" and line.discountValue > 100:
            raise ApiError(
                "discount_too_high", f"Line {n + 1}: a discount cannot be over 100%.", 422
            )
        price_paise = gst.to_paise(line.unitPrice)
        gross = gst.gross(line.quantity, price_paise)
        if line.discountKind == "amount" and gst.to_paise(line.discountValue) > gross:
            raise ApiError(
                "discount_too_high", f"Line {n + 1}: the discount is more than the line.", 422
            )
        rows.append(
            CrmQuoteItem(
                tenant_id=quote.tenant_id,
                quote_id=quote.id,
                position=n,
                kind=line.kind,
                product_id=pid,
                description=line.description.strip()[:500] or "Item",
                details=line.details.strip(),
                hsn=line.hsn,
                unit=(line.unit or "").strip().upper() or None,
                quantity=line.quantity,
                unit_price_paise=price_paise,
                discount_kind=line.discountKind,
                discount_value=line.discountValue,
                tax_pct=line.gstRate,
            )
        )
    return rows


def _keep_stored_text(
    data: qs.QuoteUpdateIn, quote: CrmQuote, old: list[CrmQuoteItem], hidden: frozenset[str]
) -> None:
    """The parties (JSON) and lines (saved as new rows) are not text columns of a saved row, so
    `field_security.keep_stored_text` does not see them: text of theirs sent back as shown keeps
    the stored text here, and changed text with a hidden marker is refused."""
    for sent, stored in ((data.billTo, quote.bill_to), (data.shipTo, quote.ship_to)):
        if sent is not None:
            for key, value in sent:
                if isinstance(value, str):
                    setattr(sent, key, kept_text(key, value, (stored or {}).get(key), hidden))
    for line in data.lines:
        line.description = kept_among(
            "description", line.description, [r.description for r in old], hidden
        )
        line.details = kept_among("details", line.details, [r.details or "" for r in old], hidden)


async def _replace_rows(db: AsyncSession, quote: CrmQuote, rows: list[CrmQuoteItem]) -> None:
    for old in await lines_of(db, quote):
        await db.delete(old)
    await db.flush()
    db.add_all(rows)
    await db.flush()


async def update_quote(
    db: AsyncSession, actor: Actor, quote_id: int, data: qs.QuoteUpdateIn
) -> qs.QuoteOut:
    quote = await visible(db, actor, quote_id, lock=True)
    if quote.status != "draft":
        raise ApiError(
            "quote_not_draft", "Only a draft can be changed. Revise it to make a new version.", 409
        )
    await _open_deal(db, actor, quote.deal_id, "change its quote")
    if data.lockVersion != (quote.lock_version or 1):
        raise ApiError(
            "stale_quote", "Someone else saved this quote. Reload it, then make your change.", 409
        )
    _check_validity(data.validUntil)
    settings = await settings_of(db, quote.tenant_id)
    seller = await seller_info(db, quote.tenant_id)
    if hidden := current().hidden:
        _keep_stored_text(data, quote, await lines_of(db, quote), hidden)
    quote.title = data.title.strip()
    quote.valid_until = data.validUntil
    quote.notes, quote.terms = data.notes, data.terms
    quote.payment_terms, quote.delivery_terms = data.paymentTerms, data.deliveryTerms
    quote.supply_type = data.supplyType
    quote.bill_to = _party(data.billTo) or {}
    quote.ship_to = _party(data.shipTo)
    quote.pos_state_code = data.posStateCode or place_of_supply(quote.bill_to, quote.ship_to)
    if data.supplyType in ("export_with_tax", "export_lut") and not data.posStateCode:
        quote.pos_state_code = "96"
    _decide_state(quote, seller, data.sameState)
    quote.quote_discount_paise = gst.to_paise(data.quoteDiscount)
    rows = await _line_rows(db, quote, data.lines)
    item_value = sum(
        gst.gross(r.quantity, r.unit_price_paise)
        - gst.line_discount(
            gst.gross(r.quantity, r.unit_price_paise), r.discount_kind, r.discount_value
        )
        for r in rows
        if r.kind == "item"
    )
    if quote.quote_discount_paise > item_value:
        raise ApiError(
            "discount_too_high", "The quote discount is more than the items are worth.", 422
        )
    await price_books.apply_books(db, quote, rows, reprice=False)
    price(quote, rows)
    refresh_approval(quote, rows, await discount_limit(db, quote, settings))
    await _replace_rows(db, quote, rows)
    quote.lock_version = (quote.lock_version or 1) + 1
    quote.updated_at = now()
    await db.flush()
    event(
        db, quote, "edited", user_id=actor.user.id, details={"total": gst.money(quote.total_paise)}
    )
    return await one(db, quote, actor)


async def refresh_from_deal(db: AsyncSession, actor: Actor, quote_id: int) -> qs.QuoteOut:
    quote = await visible(db, actor, quote_id, lock=True)
    if quote.status != "draft":
        raise ApiError("quote_not_draft", "Only a draft can take the deal's pricing again.", 409)
    await _open_deal(db, actor, quote.deal_id, "change its quote")
    items = await deal_items.items_of(db, quote.tenant_id, quote.deal_id)
    if not items:
        raise ApiError("quote_needs_items", "The deal has no pricing lines to quote.", 422)
    settings = await settings_of(db, quote.tenant_id)
    rows = _rows_from_deal(quote, items)
    await price_books.apply_books(db, quote, rows, reprice=True, keep_booked=True)
    price(quote, rows)
    refresh_approval(quote, rows, await discount_limit(db, quote, settings))
    await _replace_rows(db, quote, rows)
    quote.lock_version = (quote.lock_version or 1) + 1
    await db.flush()
    event(db, quote, "edited", user_id=actor.user.id, details={"from": "deal pricing"})
    return await one(db, quote, actor)


async def duplicate_quote(db: AsyncSession, actor: Actor, quote_id: int) -> qs.QuoteOut:
    source = await visible(db, actor, quote_id)
    await _open_deal(db, actor, source.deal_id, "quote again")
    settings = await settings_of(db, source.tenant_id)
    quote = CrmQuote(
        tenant_id=source.tenant_id,
        deal_id=source.deal_id,
        number=await next_number(db, source.tenant_id, settings),
        title=source.title,
        valid_until=today() + timedelta(days=settings.default_validity_days),
        notes=source.notes,
        terms=source.terms,
        payment_terms=source.payment_terms,
        delivery_terms=source.delivery_terms,
        same_state=source.same_state,
        supply_type=source.supply_type,
        pos_state_code=source.pos_state_code,
        bill_to=dict(source.bill_to or {}),
        ship_to=dict(source.ship_to) if source.ship_to else None,
        quote_discount_paise=source.quote_discount_paise,
        created_by=actor.user.id,
        owner_id=source.owner_id or actor.user.id,
    )
    db.add(quote)
    await db.flush()
    rows = _copy_rows(quote, await lines_of(db, source))
    price(quote, rows)
    refresh_approval(quote, rows, await discount_limit(db, quote, settings))
    db.add_all(rows)
    await db.flush()
    event(db, quote, "created", user_id=actor.user.id, details={"duplicateOf": source.number})
    _audit(db, quote, "quote.created", actor.user.id, duplicate_of=source.number)
    return await one(db, quote, actor)


# ---------------------------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------------------------


def system_actor(user: User, tenant_id: int) -> Actor:
    """Acts on the deal for a customer's own acceptance, as its owner would (the audit rows name
    the customer: audit.service.as_customer)."""
    session = cast(Session, SimpleNamespace(tenant_id=tenant_id, user_id=user.id))
    return Actor(
        user=user, session=session, role="system", permissions=["leads:read_all", "leads:write"]
    )


async def check_can_close(
    db: AsyncSession, quote: CrmQuote, *, accepting: bool
) -> list[CrmQuoteItem]:
    rows = await lines_of(db, quote)
    seller = await seller_info(db, quote.tenant_id)
    for b in blockers(quote, rows, bool(seller.gstin), None):
        if not accepting and b.code == "quote_expired":
            continue
        status = 422 if b.code in ("hsn_missing", "quote_needs_items") else 409
        raise ApiError(b.code, b.message, status)
    return rows


async def accept(
    db: AsyncSession,
    quote: CrmQuote,
    deal_actor: Actor,
    *,
    via: str,
    user_id: int | None,
    label: str | None,
    name: str | None = None,
    contact: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
    note: str | None = None,
    doc_sha: str | None = None,
) -> None:
    """The customer said yes: the quote is accepted and the deal won at its value before GST."""
    if quote.status not in OPEN:
        raise ApiError("invalid_quote_status", f"A {quote.status} quote cannot be accepted.", 409)
    deal, *_ = await deals.get(db, deal_actor, quote.deal_id, lock=True)
    # On a deal already won, a validity date that has passed since does not undo the customer's yes.
    await check_can_close(db, quote, accepting=deal.stage != "won")
    if deal.stage == "lost":
        raise ApiError("deal_lost", "This deal is lost. Reopen it before accepting.", 409)
    other = await db.scalar(
        select(CrmQuote.number).where(
            CrmQuote.tenant_id == quote.tenant_id,
            CrmQuote.deal_id == quote.deal_id,
            CrmQuote.status == "accepted",
            CrmQuote.id != quote.id,
        )
    )
    if other is not None:
        raise ApiError(
            "quote_already_accepted", f"Quote {other} is already accepted for this deal.", 409
        )
    ts = now()
    quote.status, quote.accepted_at, quote.accepted_via = "accepted", ts, via
    quote.accepted_by_name, quote.accepted_contact = name, contact or None
    quote.acceptance_ip, quote.acceptance_ua = ip, (user_agent or "")[:512] or None
    quote.accepted_version, quote.accepted_doc_sha256 = quote.version or 1, doc_sha
    quote.accepted_note = note or None
    quote.updated_at = ts
    # The deal's other offers are spent: their links stop working and they leave Open offers.
    siblings = (
        await db.scalars(
            select(CrmQuote)
            .where(
                CrmQuote.tenant_id == quote.tenant_id,
                CrmQuote.deal_id == quote.deal_id,
                CrmQuote.status.in_(OPEN),
                CrmQuote.id != quote.id,
            )
            .with_for_update()
        )
    ).all()
    for sibling in siblings:
        _cancel(db, sibling, f"Quote {quote.number} on this deal was accepted.", user_id)
    await db.flush()
    await deals.update(
        db,
        deal_actor,
        deal.id,
        schemas.DealUpdate(
            name=deal.name,
            amount=gst.rupees(quote.taxable_paise),
            stage="won",
            expectedCloseAt=deal.expected_close_at,
            version=deal.version,
        ),
        amount_from_quote=quote.number,
    )
    event(
        db,
        quote,
        "accepted",
        user_id=user_id,
        label=label,
        ip=ip,
        user_agent=user_agent,
        details={"via": via, "name": name, "contact": contact, "note": note, "sha256": doc_sha},
    )
    _audit(db, quote, "quote.status_changed", user_id, status="accepted", via=via)
    await enqueue(db, quote, "quote_accepted")


async def decline(
    db: AsyncSession,
    quote: CrmQuote,
    *,
    via: str,
    reason: str,
    user_id: int | None,
    label: str | None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    if quote.status not in OPEN:
        raise ApiError("invalid_quote_status", f"A {quote.status} quote cannot be declined.", 409)
    ts = now()
    quote.status, quote.declined_at, quote.decline_reason = "rejected", ts, reason.strip()
    quote.updated_at = ts
    await db.flush()
    event(
        db,
        quote,
        "declined",
        user_id=user_id,
        label=label,
        ip=ip,
        user_agent=user_agent,
        details={"via": via, "reason": reason.strip()},
    )
    _audit(db, quote, "quote.status_changed", user_id, status="rejected", via=via)
    await enqueue(db, quote, "quote_declined")


async def update_quote_status(
    db: AsyncSession, actor: Actor, quote_id: int, data: qs.QuoteStatusUpdate, ip: str | None
) -> qs.QuoteOut:
    """Recorded by hand: the customer said yes or no outside Janus, or the quote went out another
    way. `note` says how (WhatsApp, phone, signed copy)."""
    quote = await visible(db, actor, quote_id, lock=True)
    if data.status == quote.status:
        return await one(db, quote, actor)
    note = data.note.strip()
    if data.status == "sent":
        from janus_api.crm import quotes_send

        await quotes_send.send(db, actor, quote_id, qs.SendIn(channel="manual", note=note), ip)
        return await one(db, quote, actor)
    if len(note) < 3:
        raise ApiError(
            "note_required",
            "Say how the customer answered (for example: “Said yes on WhatsApp”).",
            422,
        )
    # Won or lost already, the quote can still be answered (`accept` refuses on a lost deal).
    await deals.get(db, actor, quote.deal_id, lock=True)
    if data.status == "accepted":
        await accept(
            db, quote, actor, via="manual", user_id=actor.user.id, label=None, note=note, ip=ip
        )
    else:
        await decline(
            db, quote, via="manual", reason=note, user_id=actor.user.id, label=None, ip=ip
        )
    return await one(db, quote, actor)


async def cancel_quote(
    db: AsyncSession, actor: Actor, quote_id: int, data: qs.ReasonIn
) -> qs.QuoteOut:
    quote = await visible(db, actor, quote_id, lock=True)
    if quote.status not in OPEN:
        raise ApiError("invalid_quote_status", f"A {quote.status} quote cannot be cancelled.", 409)
    _cancel(db, quote, data.reason, actor.user.id)
    await db.flush()
    return await one(db, quote, actor)


def _cancel(db: AsyncSession, quote: CrmQuote, reason: str, user_id: int | None) -> None:
    ts = now()
    quote.status, quote.cancelled_at, quote.cancel_reason = "cancelled", ts, reason.strip()
    # The customer's link stops working.
    quote.public_token_hash = None
    quote.updated_at = ts
    event(db, quote, "cancelled", user_id=user_id, details={"reason": reason.strip()})
    _audit(db, quote, "quote.status_changed", user_id, status="cancelled")


async def on_deal_reopened(db: AsyncSession, tenant_id: int, deal_id: int, user_id: int) -> None:
    """A deal won from a quote is reopened: its accepted quote is cancelled so the deal can be
    quoted again. Refused while an invoice raised from that quote still stands."""
    from janus_api.finance.models import FinanceCreditNote, FinanceInvoice

    quote = await db.scalar(
        select(CrmQuote)
        .where(
            CrmQuote.tenant_id == tenant_id,
            CrmQuote.deal_id == deal_id,
            CrmQuote.status == "accepted",
        )
        .with_for_update()
    )
    if quote is None:
        return
    invoice = await db.scalar(
        select(FinanceInvoice).where(
            FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.quote_id == quote.id
        )
    )
    if invoice is not None:
        credited = await db.scalar(
            select(func.coalesce(func.sum(FinanceCreditNote.amount_paise), 0)).where(
                FinanceCreditNote.invoice_id == invoice.id, FinanceCreditNote.status == "approved"
            )
        )
        if int(credited or 0) < invoice.total_paise:
            raise ApiError(
                "quote_invoiced",
                f"Quote {quote.number} is invoiced as {invoice.number}. Raise a credit note on"
                f" {invoice.number} for the full amount first.",
                409,
            )
    _cancel(db, quote, "deal reopened", user_id)
    await db.flush()


async def revise_quote(
    db: AsyncSession, actor: Actor, quote_id: int, data: qs.QuoteReviseIn
) -> qs.QuoteOut:
    """A new version of a sent, declined or expired quote: same number, next revision, as an
    editable draft. The buyer's GSTIN and state are read again, so the tax split is right."""
    tenant_id = actor.session.tenant_id
    quote = await visible(db, actor, quote_id, lock=True)
    if quote.status not in ("sent", "rejected", "expired"):
        raise ApiError(
            "invalid_state",
            "An accepted quote is final."
            if quote.status == "accepted"
            else "Only a sent, declined or expired quote can be revised.",
            409,
        )
    _deal, _lead, contact, _owner = await deals.get(db, actor, quote.deal_id, lock=True)
    if _deal.stage in ("won", "lost"):
        raise ApiError("deal_closed", "This deal is closed. Reopen it to revise its quote.", 409)
    _check_validity(data.validUntil)
    rows = await lines_of(db, quote)
    frozen = await db.scalar(
        select(CrmQuoteVersion.id).where(
            CrmQuoteVersion.quote_id == quote.id, CrmQuoteVersion.version == (quote.version or 1)
        )
    )
    if frozen is None:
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
                    "taxable": gst.money(quote.taxable_paise),
                    "cgst": gst.money(quote.cgst_paise),
                    "sgst": gst.money(quote.sgst_paise),
                    "igst": gst.money(quote.igst_paise),
                    "total": gst.money(quote.total_paise),
                    "items": [line_out(r).model_dump() for r in rows],
                },
                created_by=actor.user.id,
            )
        )
    settings = await settings_of(db, tenant_id)
    seller = await seller_info(db, tenant_id)
    fresh = await bill_to_for(db, contact)
    bill_to = dict(quote.bill_to or {})
    for key in ("gstin", "state", "stateCode"):
        bill_to[key] = fresh[key]
    quote.bill_to = bill_to
    quote.pos_state_code = place_of_supply(bill_to, quote.ship_to)
    if quote.supply_type in ("export_with_tax", "export_lut"):
        quote.pos_state_code = "96"
    _decide_state(quote, seller, None)
    quote.version = (quote.version or 1) + 1
    quote.status, quote.sent_at, quote.issued_on = "draft", None, None
    quote.declined_at = quote.decline_reason = quote.expired_at = None
    quote.reminders_sent, quote.last_reminder_at = 0, None
    if data.notes is not None:
        quote.notes = data.notes.strip()
    if data.validUntil is not None:
        quote.valid_until = data.validUntil
    elif quote.valid_until is None or quote.valid_until < today():
        quote.valid_until = today() + timedelta(days=settings.default_validity_days)
    price(quote, rows)
    refresh_approval(quote, rows, await discount_limit(db, quote, settings))
    quote.lock_version = (quote.lock_version or 1) + 1
    quote.updated_at = now()
    await db.flush()
    event(
        db, quote, "revised", user_id=actor.user.id, details={"total": gst.money(quote.total_paise)}
    )
    _audit(db, quote, "quote.revised", actor.user.id)
    return await one(db, quote, actor)


async def fix_hsn(
    db: AsyncSession, actor: Actor, quote_id: int, item_id: int, data: qs.HsnFixIn, ip: str | None
) -> qs.QuoteOut:
    """An accepted quote missing an HSN/SAC code gets it, so it can be invoiced. No money moves."""
    quote = await visible(db, actor, quote_id, lock=True)
    if quote.status != "accepted":
        raise ApiError("quote_not_accepted", "Change a draft's lines on the quote itself.", 409)
    row = await db.scalar(
        select(CrmQuoteItem).where(
            CrmQuoteItem.tenant_id == quote.tenant_id,
            CrmQuoteItem.quote_id == quote.id,
            CrmQuoteItem.id == item_id,
        )
    )
    if row is None:
        raise ApiError("not_found", "Quote line not found.", 404)
    old = row.hsn or ""
    row.hsn = data.hsn
    await db.flush()
    event(
        db,
        quote,
        "hsn_corrected",
        user_id=actor.user.id,
        ip=ip,
        details={"line": row.position + 1, "from": old, "to": data.hsn},
    )
    _audit(
        db,
        quote,
        "quote.hsn_corrected",
        actor.user.id,
        line=row.position + 1,
        old=old,
        new=data.hsn,
    )
    return await one(db, quote, actor)


# ---------------------------------------------------------------------------------------------
# Discount approval
# ---------------------------------------------------------------------------------------------


async def request_approval(
    db: AsyncSession, actor: Actor, quote_id: int, data: qs.NoteIn
) -> qs.QuoteOut:
    from janus_api.push import service as push

    quote = await visible(db, actor, quote_id, lock=True)
    if quote.status != "draft" or quote.approval_state not in ("required", "rejected"):
        raise ApiError("approval_not_needed", "This quote does not need approval now.", 409)
    rows = await lines_of(db, quote)
    quote.approval_state = "pending"
    quote.approval_for_hash = pricing_hash(quote, rows)
    quote.approval_requested_by, quote.approval_requested_at = actor.user.id, now()
    quote.approval_note = data.note.strip() or None
    await db.flush()
    event(
        db,
        quote,
        "approval_requested",
        user_id=actor.user.id,
        details={"discountPct": _pct(quote.max_discount_pct), "note": data.note.strip()},
    )
    _audit(db, quote, "quote.approval_requested", actor.user.id)
    for approver in await approvers(db, quote.tenant_id, exclude=quote.owner_id):
        await push.send_to_user(
            db,
            approver,
            [quote.tenant_id],
            {
                "title": f"Approve discount on {quote.number}",
                "body": f"{_pct(quote.max_discount_pct)}% off · {gst.money(quote.total_paise)} ₹"[
                    :200
                ],
                "url": f"/quotes/{quote.id}",
                "tag": f"quote-approval-{quote.id}",
            },
        )
    from janus_api.core.tenancy import set_context

    await set_context(db, tenant_id=quote.tenant_id, user_id=actor.user.id)
    return await one(db, quote, actor)


async def approvers(db: AsyncSession, tenant_id: int, exclude: int | None) -> list[int]:
    """People in the company who hold quotes:approve (never the quote's owner)."""
    from janus_api.org.models import Membership, Role

    rows = (
        await db.execute(
            select(Membership.user_id, Role.permissions, Membership.extra_permissions)
            .join(Role, Role.id == Membership.role_id)
            .where(Membership.tenant_id == tenant_id, Membership.status == "active")
        )
    ).all()
    return [
        int(user_id)
        for user_id, permissions, extra in rows
        if "quotes:approve" in [*(permissions or []), *(extra or [])] and user_id != exclude
    ]


async def decide_approval(
    db: AsyncSession, actor: Actor, quote_id: int, approve: bool, note: str
) -> qs.QuoteOut:
    quote = await visible(db, actor, quote_id, lock=True)
    if quote.approval_state != "pending":
        raise ApiError("approval_not_pending", "There is no approval request on this quote.", 409)
    if quote.owner_id == actor.user.id or quote.approval_requested_by == actor.user.id:
        raise ApiError(
            "self_approval", "Someone other than the quote's owner must approve its discount.", 403
        )
    rows = await lines_of(db, quote)
    if quote.approval_for_hash != pricing_hash(quote, rows):
        quote.approval_state = "required"
        await db.flush()
        raise ApiError("approval_stale", "The quote changed after approval was asked for.", 409)
    quote.approval_state = "approved" if approve else "rejected"
    quote.approved_by, quote.approved_at = actor.user.id, now()
    quote.approval_note = note.strip() or quote.approval_note
    await db.flush()
    kind = "approved" if approve else "approval_rejected"
    event(db, quote, kind, user_id=actor.user.id, details={"note": note.strip()})
    _audit(db, quote, f"quote.{kind}", actor.user.id)
    return await one(db, quote, actor)


async def set_reminders(
    db: AsyncSession, actor: Actor, quote_id: int, data: qs.RemindersIn
) -> qs.QuoteOut:
    quote = await visible(db, actor, quote_id, lock=True)
    quote.reminders_paused = data.paused
    await db.flush()
    event(
        db, quote, "reminders_paused" if data.paused else "reminders_resumed", user_id=actor.user.id
    )
    return await one(db, quote, actor)


# ---------------------------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------------------------


async def list_versions(db: AsyncSession, actor: Actor, quote_id: int) -> list[qs.QuoteVersionOut]:
    quote = await visible(db, actor, quote_id)
    versions = (
        await db.scalars(
            select(CrmQuoteVersion)
            .where(
                CrmQuoteVersion.tenant_id == quote.tenant_id, CrmQuoteVersion.quote_id == quote_id
            )
            .order_by(CrmQuoteVersion.version.desc())
        )
    ).all()
    out = []
    for v in versions:
        doc = v.document or {}
        snap = v.snapshot or {}
        totals = doc.get("totals") or {}
        out.append(
            qs.QuoteVersionOut(
                id=str(v.id),
                quoteId=str(v.quote_id),
                version=v.version,
                sent=v.sha256 is not None,
                sha256=v.sha256,
                issuedOn=v.issued_on,
                sentAt=v.sent_at,
                total=totals.get("total") or snap.get("total"),
                lines=len(doc.get("lines") or snap.get("items") or []),
                status=snap.get("status") if not v.sha256 else "sent",
                createdBy=str(v.created_by) if v.created_by else None,
                createdAt=v.created_at,
                snapshot={
                    "total": totals.get("total") or snap.get("total"),
                    "taxable": totals.get("taxable") or snap.get("taxable"),
                    "items": [
                        {"description": line.get("description"), "taxable": line.get("taxable")}
                        for line in (doc.get("lines") or snap.get("items") or [])
                    ],
                },
            )
        )
    return out


async def list_events(db: AsyncSession, actor: Actor, quote_id: int) -> list[qs.QuoteEventOut]:
    from janus_api.whatsapp.models import Message

    quote = await visible(db, actor, quote_id)
    rows = (
        await db.execute(
            select(CrmQuoteEvent, User.name, Message.status)
            .outerjoin(User, User.id == CrmQuoteEvent.actor_user_id)
            .outerjoin(Message, Message.id == CrmQuoteEvent.message_id)
            .where(CrmQuoteEvent.tenant_id == quote.tenant_id, CrmQuoteEvent.quote_id == quote.id)
            .order_by(CrmQuoteEvent.id.desc())
            .limit(200)
        )
    ).all()
    return [
        qs.QuoteEventOut(
            id=str(e.id),
            version=e.version,
            kind=e.kind,
            channel=e.channel,
            actorName=e.actor_label or name,
            ip=e.ip,
            details=dict(e.details or {}),
            delivery=status,
            at=e.at,
        )
        for e, name, status in rows
    ]


# ---------------------------------------------------------------------------------------------
# For Finance
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class InvoiceLine:
    description: str
    hsn: str | None
    unit: str | None
    quantity: Decimal
    unit_price_paise: int
    discount_paise: int
    gst_rate: Decimal


@dataclass(frozen=True)
class QuoteForInvoice:
    """An accepted quote as Finance needs it to raise the invoice."""

    id: int
    number: str
    deal_id: int
    contact_id: int
    customer: str
    company: str
    same_state: bool
    supply_type: str
    pos_state_code: str | None
    buyer_gstin: str | None
    total_paise: int
    lines: list[InvoiceLine]


async def quote_for_invoice(
    db: AsyncSession, tenant_id: int, quote_id: int
) -> QuoteForInvoice | None:
    """The quote, if it exists and was accepted; None otherwise."""
    row = (
        await db.execute(
            select(CrmQuote, Lead.contact_id, Contact.name, Contact.company)
            .join(Deal, (Deal.id == CrmQuote.deal_id) & (Deal.tenant_id == CrmQuote.tenant_id))
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(
                CrmQuote.tenant_id == tenant_id,
                CrmQuote.id == quote_id,
                CrmQuote.status == "accepted",
            )
        )
    ).first()
    if row is None:
        return None
    quote, contact_id, name, company = row
    bill_to = quote.bill_to or {}
    return QuoteForInvoice(
        id=quote.id,
        number=quote.number,
        deal_id=quote.deal_id,
        contact_id=int(contact_id),
        customer=bill_to.get("name") or name or company or "Customer",
        company=bill_to.get("company") or company or "",
        same_state=bool(quote.same_state),
        supply_type=quote.supply_type,
        pos_state_code=quote.pos_state_code,
        buyer_gstin=bill_to.get("gstin") or None,
        total_paise=quote.total_paise,
        lines=[
            InvoiceLine(
                description=r.description,
                hsn=r.hsn,
                unit=r.unit,
                quantity=r.quantity,
                unit_price_paise=r.unit_price_paise,
                discount_paise=r.discount_paise,
                gst_rate=r.tax_pct,
            )
            for r in await lines_of(db, quote)
        ],
    )
