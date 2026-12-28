"""Invoices, payments and credit notes on the server, held in paise.

The server computes every invoice total and every amount still due, so the screen cannot send a
total that disagrees with its lines. A payment or credit note locks its invoice, checks what is
still due, and writes its row and audit entry in one transaction. A request carries an
Idempotency-Key, so a retry returns the first result and never books money twice. Every endpoint
needs billing:manage.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit import service as audit
from janus_api.auth.service import Actor
from janus_api.core import gst
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.gst import GstSlab
from janus_api.core.numbering import one_at_a_time
from janus_api.crm import overview as crm_overview
from janus_api.finance.models import (
    FinanceCreditNote,
    FinanceInvoice,
    FinanceInvoiceLine,
    FinancePayment,
)
from janus_api.finance.overview import invoice_bills, invoices_for_quotes
from janus_api.rules.service import ensure_open

router = APIRouter(prefix="/v1/finance", tags=["Finance"])
Billing = Annotated[Actor, Depends(require("billing:manage"))]

MAX_PAISE = 10**15
MAX_LINES = 50
PaymentMethod = Literal["UPI", "Bank transfer", "Cash", "Cheque"]


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


class LineIn(BaseModel):
    item: str = Field(min_length=2, max_length=200)
    hsn: str = Field(pattern=r"^\d{4,8}$")
    qty: Decimal = Field(gt=0, le=1_000_000, max_digits=12, decimal_places=3)
    rate_paise: int = Field(gt=0, le=MAX_PAISE)
    # Any GST rate in core/gst.py RATES: 0, 0.1, 0.25, 1.5, 3, 5, 6, 12, 18, 28 or 40.
    gst_rate: GstSlab
    # Taken off the line before tax (a quote's line and quote-level discounts).
    discount_paise: int = Field(default=0, ge=0, le=MAX_PAISE)
    unit: str | None = Field(default=None, max_length=10)


class InvoiceCreate(BaseModel):
    customer: str = Field(min_length=2, max_length=160)
    customer_company: str = Field(default="", max_length=160)
    deal_ref: str | None = Field(default=None, max_length=80)
    # The CRM customer, when known; taken from the deal when the invoice is raised from one.
    contact_id: int | None = Field(default=None, gt=0)
    invoice_date: date
    due_date: date
    same_state: bool
    supply_type: gst.SupplyType = "b2b"
    pos_state_code: str | None = Field(default=None, pattern=r"^\d{2}$")
    buyer_gstin: str | None = Field(default=None, max_length=15)
    lines: list[LineIn] = Field(min_length=1, max_length=MAX_LINES)


class PaymentIn(BaseModel):
    amount_paise: int = Field(gt=0, le=MAX_PAISE)
    method: PaymentMethod
    reference: str = Field(min_length=3, max_length=80)
    paid_on: date


class CreditNoteIn(BaseModel):
    amount_paise: int = Field(gt=0, le=MAX_PAISE)
    kind: Literal["credit", "write-off"]
    reason: str = Field(min_length=3, max_length=300)
    noted_on: date
    ticket_ref: str | None = Field(default=None, max_length=64)


class RejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class LineOut(BaseModel):
    item: str
    hsn: str
    qty: float
    rate_paise: int
    gst_rate: float
    discount_paise: int = 0
    unit: str | None = None
    # Stored per line on invoices made since the equal-halves rule (migration 0139).
    taxable_paise: int | None = None
    cgst_paise: int | None = None
    sgst_paise: int | None = None
    igst_paise: int | None = None


class PaymentOut(BaseModel):
    id: str
    amount_paise: int
    method: str
    reference: str
    paid_on: date
    recorded_by: str


class CreditNoteOut(BaseModel):
    id: str
    number: str
    kind: str
    amount_paise: int
    reason: str
    status: str
    noted_on: date
    ticket_ref: str | None
    created_by: str
    approved_by: str | None
    rejected_by: str | None
    rejected_reason: str | None


class InvoiceOut(BaseModel):
    id: str
    number: str
    customer: str
    customer_company: str
    deal_ref: str | None
    # The CRM customer it is for.
    contact_id: int | None = None
    invoice_date: date
    due_date: date
    same_state: bool
    supply_type: str = "b2b"
    pos_state_code: str | None = None
    buyer_gstin: str | None = None
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int
    total_paise: int
    # An opening balance from before Janus, not a sale.
    opening: bool = False
    paid_paise: int
    credited_paise: int
    due_paise: int
    created_by: str
    lines: list[LineOut]
    payments: list[PaymentOut]
    credit_notes: list[CreditNoteOut]


def _line_figures(lines: list[LineIn], same_state: bool, supply_type: str) -> list[gst.LineTax]:
    """Each line's taxable value and tax, the same maths as a quote (core/gst.py): CGST and SGST
    are each half the rate on the line, so they are always equal."""
    taxable: list[tuple[int, Decimal]] = []
    for n, line in enumerate(lines, 1):
        value = gst.gross(line.qty, line.rate_paise)
        if line.discount_paise > value:
            raise ApiError(
                "discount_too_high", f"Line {n}: the discount is more than the line.", 422
            )
        taxable.append((value - line.discount_paise, line.gst_rate))
    return gst.totals(taxable, gst.mode(supply_type, same_state))[0]


def _line_out(line: FinanceInvoiceLine) -> LineOut:
    return LineOut(
        item=line.item,
        hsn=line.hsn,
        qty=float(line.qty),
        rate_paise=line.rate_paise,
        gst_rate=float(line.gst_rate),
        discount_paise=line.discount_paise or 0,
        unit=line.unit,
        taxable_paise=line.taxable_paise,
        cgst_paise=line.cgst_paise,
        sgst_paise=line.sgst_paise,
        igst_paise=line.igst_paise,
    )


async def _invoice(
    db: Db, tenant_id: int, invoice_id: int, *, lock: bool = False
) -> FinanceInvoice:
    query = select(FinanceInvoice).where(
        FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.id == invoice_id
    )
    if lock:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        raise ApiError("not_found", "Invoice not found.", 404)
    return row


async def _credit_note(db: Db, tenant_id: int, note_id: int) -> FinanceCreditNote:
    row = await db.scalar(
        select(FinanceCreditNote)
        .where(FinanceCreditNote.tenant_id == tenant_id, FinanceCreditNote.id == note_id)
        .with_for_update()
    )
    if row is None:
        raise ApiError("not_found", "Credit note not found.", 404)
    return row


def _credited(notes: list[FinanceCreditNote], *, pending: bool) -> int:
    """Credit notes that reduce what is owed. Pending notes count when `pending` is set."""
    return sum(
        note.amount_paise
        for note in notes
        if note.status == "approved" or (pending and note.status == "pending")
    )


async def _invoice_out(db: Db, row: FinanceInvoice) -> InvoiceOut:
    lines = (
        await db.scalars(
            select(FinanceInvoiceLine)
            .where(FinanceInvoiceLine.invoice_id == row.id)
            .order_by(FinanceInvoiceLine.position)
        )
    ).all()
    payments = (
        await db.scalars(
            select(FinancePayment)
            .where(FinancePayment.invoice_id == row.id)
            .order_by(FinancePayment.id)
        )
    ).all()
    notes = (
        await db.scalars(
            select(FinanceCreditNote)
            .where(FinanceCreditNote.invoice_id == row.id)
            .order_by(FinanceCreditNote.id)
        )
    ).all()
    paid = sum(payment.amount_paise for payment in payments)
    credited = _credited(list(notes), pending=False)
    return InvoiceOut(
        id=str(row.id),
        number=row.number,
        customer=row.customer,
        customer_company=row.customer_company,
        deal_ref=row.deal_ref,
        contact_id=row.contact_id,
        invoice_date=row.invoice_date,
        due_date=row.due_date,
        same_state=row.same_state,
        supply_type=row.supply_type,
        pos_state_code=row.pos_state_code,
        buyer_gstin=row.buyer_gstin,
        taxable_paise=row.taxable_paise,
        opening=row.opening,
        cgst_paise=row.cgst_paise,
        sgst_paise=row.sgst_paise,
        igst_paise=row.igst_paise,
        total_paise=row.total_paise,
        paid_paise=paid,
        credited_paise=credited,
        due_paise=max(0, row.total_paise - paid - credited),
        created_by=row.created_by_name,
        lines=[_line_out(line) for line in lines],
        payments=[
            PaymentOut(
                id=str(payment.id),
                amount_paise=payment.amount_paise,
                method=payment.method,
                reference=payment.reference,
                paid_on=payment.paid_on,
                recorded_by=payment.recorded_by_name,
            )
            for payment in payments
        ],
        credit_notes=[_note_out(note) for note in notes],
    )


def _note_out(note: FinanceCreditNote) -> CreditNoteOut:
    return CreditNoteOut(
        id=str(note.id),
        number=note.number,
        kind=note.kind,
        amount_paise=note.amount_paise,
        reason=note.reason,
        status=note.status,
        noted_on=note.noted_on,
        ticket_ref=note.ticket_ref,
        created_by=note.created_by_name,
        approved_by=note.approved_by_name,
        rejected_by=note.rejected_by_name,
        rejected_reason=note.rejected_reason,
    )


async def _notes_of(db: Db, invoice_id: int) -> list[FinanceCreditNote]:
    return list(
        (
            await db.scalars(
                select(FinanceCreditNote).where(FinanceCreditNote.invoice_id == invoice_id)
            )
        ).all()
    )


async def _due(db: Db, row: FinanceInvoice) -> int:
    paid = await db.scalar(
        select(func.coalesce(func.sum(FinancePayment.amount_paise), 0)).where(
            FinancePayment.invoice_id == row.id
        )
    )
    credited = _credited(await _notes_of(db, row.id), pending=False)
    return row.total_paise - int(paid or 0) - credited


def _replayed(row_matches: bool) -> None:
    if not row_matches:
        raise ApiError(
            "idempotency_conflict", "This Idempotency-Key was used for a different request.", 409
        )


class DealLineOut(BaseModel):
    description: str
    productName: str | None
    quantity: str
    unitPrice: str
    lineTotal: str
    hsn: str | None
    unit: str | None
    gstRate: str


class DealToInvoiceOut(BaseModel):
    id: str
    name: str
    customerName: str
    company: str
    # The GST state of the customer in the CRM, when known, to tell IGST from CGST and SGST.
    customerState: str | None
    amount: str
    stage: Literal["won"] = "won"
    items: list[DealLineOut]


@router.get("/deals", response_model=list[DealToInvoiceOut])
async def deals_to_invoice(
    actor: Billing,
    db: Db,
    q: Annotated[str, Query(max_length=100)] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 50,
    after_id: Annotated[int, Query(ge=0)] = 0,
    deal: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None,
) -> list[DealToInvoiceOut]:
    """Won CRM deals not invoiced yet, with their customer and priced lines, for whoever raises
    invoices: Finance needs no CRM access to bill a won deal. `deal` adds that won deal even if
    it is invoiced (a further part of it)."""
    rows = await crm_overview.deals_to_invoice(
        db,
        actor.session.tenant_id,
        search=q.strip() or None,
        after_id=after_id,
        limit=limit,
        also=deal,
    )
    return [
        DealToInvoiceOut(
            id=str(row.id),
            name=row.name,
            customerName=row.customer,
            company=row.company,
            customerState=row.state,
            amount=format(row.amount, ".2f"),
            items=[
                DealLineOut(
                    description=line.description,
                    productName=line.product,
                    quantity=format(line.quantity, ".2f"),
                    unitPrice=format(line.unit_price, ".2f"),
                    lineTotal=format(line.taxable, ".2f"),
                    hsn=line.hsn,
                    unit=line.unit,
                    gstRate=format(line.gst_rate, ".2f"),
                )
                for line in row.lines
            ],
        )
        for row in rows
    ]


@router.get("/invoices", response_model=list[InvoiceOut])
async def list_invoices(
    actor: Billing,
    db: Db,
    limit: int = 200,
    after_id: int = 0,
    deals: Annotated[str, Query(max_length=2000, pattern=r"^[0-9,]*$")] = "",
) -> list[InvoiceOut]:
    """`deals` (comma-separated CRM deal ids) keeps only the invoices that still bill them, so the
    New invoice dialog can say which deals are already billed."""
    deal_refs = [ref for ref in deals.split(",") if ref]
    return await invoice_page(db, actor.session.tenant_id, limit, after_id, deal_refs)


async def invoice_page(
    db: AsyncSession,
    tenant_id: int,
    limit: int,
    after_id: int,
    deal_refs: list[str] | None = None,
) -> list[InvoiceOut]:
    """A page of the company's invoices, newest first, with their lines, payments and credit
    notes. Also read by the Portfolio, for those who see a shared company's money."""
    limit = min(max(limit, 1), 500)
    query = (
        select(FinanceInvoice)
        .where(FinanceInvoice.tenant_id == tenant_id)
        .order_by(FinanceInvoice.id.desc())
        .limit(limit)
    )
    if after_id:
        query = query.where(FinanceInvoice.id < after_id)
    if deal_refs:
        query = query.where(FinanceInvoice.deal_ref.in_(deal_refs), invoice_bills())
    rows = list((await db.scalars(query)).all())
    if not rows:
        return []
    ids = [row.id for row in rows]
    # Batch-load lines, payments and credit notes for all invoices in one query each.
    all_lines = (
        await db.scalars(
            select(FinanceInvoiceLine)
            .where(FinanceInvoiceLine.invoice_id.in_(ids))
            .order_by(FinanceInvoiceLine.invoice_id, FinanceInvoiceLine.position)
        )
    ).all()
    all_payments = (
        await db.scalars(
            select(FinancePayment)
            .where(FinancePayment.invoice_id.in_(ids))
            .order_by(FinancePayment.id)
        )
    ).all()
    all_notes = (
        await db.scalars(
            select(FinanceCreditNote)
            .where(FinanceCreditNote.invoice_id.in_(ids))
            .order_by(FinanceCreditNote.id)
        )
    ).all()
    lines_by_inv: dict[int, list[FinanceInvoiceLine]] = {}
    for line in all_lines:
        lines_by_inv.setdefault(line.invoice_id, []).append(line)
    payments_by_inv: dict[int, list[FinancePayment]] = {}
    for payment in all_payments:
        payments_by_inv.setdefault(payment.invoice_id, []).append(payment)
    notes_by_inv: dict[int, list[FinanceCreditNote]] = {}
    for note in all_notes:
        notes_by_inv.setdefault(note.invoice_id, []).append(note)
    result: list[InvoiceOut] = []
    for row in rows:
        inv_lines = lines_by_inv.get(row.id, [])
        inv_payments = payments_by_inv.get(row.id, [])
        inv_notes = notes_by_inv.get(row.id, [])
        paid = sum(p.amount_paise for p in inv_payments)
        credited = _credited(inv_notes, pending=False)
        result.append(
            InvoiceOut(
                id=str(row.id),
                number=row.number,
                customer=row.customer,
                customer_company=row.customer_company,
                deal_ref=row.deal_ref,
                contact_id=row.contact_id,
                invoice_date=row.invoice_date,
                due_date=row.due_date,
                same_state=row.same_state,
                supply_type=row.supply_type,
                pos_state_code=row.pos_state_code,
                buyer_gstin=row.buyer_gstin,
                taxable_paise=row.taxable_paise,
                opening=row.opening,
                cgst_paise=row.cgst_paise,
                sgst_paise=row.sgst_paise,
                igst_paise=row.igst_paise,
                total_paise=row.total_paise,
                paid_paise=paid,
                credited_paise=credited,
                due_paise=max(0, row.total_paise - paid - credited),
                created_by=row.created_by_name,
                lines=[_line_out(line) for line in inv_lines],
                payments=[
                    PaymentOut(
                        id=str(p.id),
                        amount_paise=p.amount_paise,
                        method=p.method,
                        reference=p.reference,
                        paid_on=p.paid_on,
                        recorded_by=p.recorded_by_name,
                    )
                    for p in inv_payments
                ],
                credit_notes=[_note_out(note) for note in inv_notes],
            )
        )
    return result


async def _raise_invoice(
    db: Db,
    actor: Actor,
    data: InvoiceCreate,
    idempotency_key: str,
    ip: str | None,
    quote_id: int | None = None,
) -> tuple[FinanceInvoice, bool]:
    """The invoice, and whether it already existed (a replay of the same request)."""
    tenant_id = actor.session.tenant_id
    if data.due_date < data.invoice_date:
        raise ApiError("due_before_invoice", "The due date cannot be before the invoice date.", 422)
    figures = _line_figures(data.lines, data.same_state, data.supply_type)
    taxable = sum(f.taxable for f in figures)
    cgst, sgst = sum(f.cgst for f in figures), sum(f.sgst for f in figures)
    igst = sum(f.igst for f in figures)
    await one_at_a_time(db, tenant_id, "invoice")
    existing = await db.scalar(
        select(FinanceInvoice).where(
            FinanceInvoice.tenant_id == tenant_id,
            FinanceInvoice.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        # The key names what is billed (one milestone, one quotation), so someone else may have
        # billed it first, with other tax or amounts: say where, as nobody sees the key.
        if (
            existing.customer != data.customer.strip()
            or existing.total_paise != taxable + cgst + sgst + igst
        ):
            raise ApiError(
                "idempotency_conflict",
                f"This is already billed on {existing.number}, with different details."
                " Reload to see it.",
                409,
            )
        return existing, True
    await ensure_open(db, tenant_id, data.invoice_date)
    # Link the invoice to its CRM customer: the one given, else the customer of its deal.
    contact_id = data.contact_id
    if contact_id is None and data.deal_ref and data.deal_ref.isdigit():
        contact_id = await crm_overview.deal_customer(db, tenant_id, int(data.deal_ref))
    if contact_id is not None and not await crm_overview.customer_exists(db, tenant_id, contact_id):
        raise ApiError("customer_not_found", "That customer was not found.", 404)
    # Opening balances have their own series, so the invoice series stays continuous.
    count = await db.scalar(
        select(func.count())
        .select_from(FinanceInvoice)
        .where(FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.opening.is_(False))
    )
    row = FinanceInvoice(
        tenant_id=tenant_id,
        number=f"INV-{data.invoice_date.year}-{101 + (count or 0):04d}",
        customer=data.customer.strip(),
        customer_company=data.customer_company.strip(),
        deal_ref=data.deal_ref,
        contact_id=contact_id,
        quote_id=quote_id,
        invoice_date=data.invoice_date,
        due_date=data.due_date,
        same_state=data.same_state,
        supply_type=data.supply_type,
        pos_state_code=data.pos_state_code,
        buyer_gstin=(data.buyer_gstin or "").strip().upper() or None,
        taxable_paise=taxable,
        cgst_paise=cgst,
        sgst_paise=sgst,
        igst_paise=igst,
        total_paise=taxable + cgst + sgst + igst,
        created_by=actor.user.id,
        created_by_name=actor.user.name,
        idempotency_key=idempotency_key,
    )
    db.add(row)
    await db.flush()
    for position, (line, figure) in enumerate(zip(data.lines, figures, strict=True)):
        db.add(
            FinanceInvoiceLine(
                tenant_id=tenant_id,
                invoice_id=row.id,
                position=position,
                item=line.item.strip(),
                hsn=line.hsn,
                qty=line.qty,
                rate_paise=line.rate_paise,
                gst_rate=line.gst_rate,
                discount_paise=line.discount_paise,
                unit=line.unit,
                taxable_paise=figure.taxable,
                cgst_paise=figure.cgst,
                sgst_paise=figure.sgst,
                igst_paise=figure.igst,
            )
        )
    await db.flush()
    audit.record(
        db,
        "finance.invoice_created",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={
            "invoice": row.number,
            "total_paise": row.total_paise,
            "customer": (row.customer_company or row.customer)[:160],
            **({"quote_id": quote_id} if quote_id else {}),
        },
    )
    return row, False


@router.post("/invoices", response_model=InvoiceOut, status_code=201)
async def create_invoice(
    data: InvoiceCreate,
    actor: Billing,
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=80)],
) -> InvoiceOut:
    row, replayed = await _raise_invoice(db, actor, data, idempotency_key, request_ip(request))
    if replayed:
        response.status_code = 200
    return await _invoice_out(db, row)


class FromQuoteIn(BaseModel):
    invoice_date: date
    due_date: date


@router.post("/invoices/from-quote/{quote_id}", response_model=InvoiceOut, status_code=201)
async def invoice_from_quote(
    quote_id: int,
    data: FromQuoteIn,
    actor: Billing,
    db: Db,
    request: Request,
    response: Response,
) -> InvoiceOut:
    """The tax invoice for an accepted CRM quote: its customer, lines, HSN codes and GST, exactly.
    One invoice per quote; asking again returns the one already raised."""
    tenant_id = actor.session.tenant_id
    already = await db.scalar(
        select(FinanceInvoice).where(
            FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.quote_id == quote_id
        )
    )
    if already is not None:
        response.status_code = 200
        return await _invoice_out(db, already)
    quote = await crm_overview.quote_for_invoice(db, tenant_id, quote_id)
    if quote is None:
        raise ApiError("quote_not_accepted", "Only an accepted quote can be invoiced.", 409)
    billed = (await invoices_for_quotes(db, tenant_id, {quote_id: quote.deal_id})).get(quote_id)
    if billed is not None:
        raise ApiError(
            "deal_invoiced",
            f"The deal of quote {quote.number} is already invoiced as {billed[1]}. Open that"
            " invoice, or raise a further invoice from the deal if this bills another part of it.",
            409,
        )
    missing = [str(n) for n, line in enumerate(quote.lines, 1) if not line.hsn]
    if missing:
        raise ApiError(
            "hsn_missing",
            f"Line {', '.join(missing)} of quote {quote.number} has no HSN or SAC code. Add it on"
            " the accepted quote (Fix HSN), then raise the invoice.",
            422,
        )
    lines = [
        LineIn(
            item=(line.description[:200] if len(line.description.strip()) >= 2 else f"Item {n}"),
            hsn=str(line.hsn),
            qty=line.quantity,
            rate_paise=line.unit_price_paise,
            gst_rate=line.gst_rate,
            discount_paise=line.discount_paise,
            unit=line.unit,
        )
        for n, line in enumerate(quote.lines, 1)
        if line.unit_price_paise > 0
    ]
    if not lines:
        raise ApiError("quote_empty", "This quote has nothing to invoice.", 422)
    row, _ = await _raise_invoice(
        db,
        actor,
        InvoiceCreate(
            customer=quote.customer if len(quote.customer.strip()) >= 2 else "Customer",
            customer_company=quote.company,
            deal_ref=str(quote.deal_id),
            contact_id=quote.contact_id,
            invoice_date=data.invoice_date,
            due_date=data.due_date,
            same_state=quote.same_state,
            supply_type=quote.supply_type,
            pos_state_code=quote.pos_state_code,
            buyer_gstin=quote.buyer_gstin,
            lines=lines,
        ),
        f"quote:{quote.id}",
        request_ip(request),
        quote_id=quote.id,
    )
    if row.total_paise != quote.total_paise:
        raise ApiError(
            "totals_mismatch",
            f"The invoice would not equal quote {quote.number}. Nothing was raised.",
            409,
        )
    return await _invoice_out(db, row)


@router.post("/invoices/{invoice_id}/payments", response_model=InvoiceOut, status_code=201)
async def record_payment(
    invoice_id: int,
    data: PaymentIn,
    actor: Billing,
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=80)],
) -> InvoiceOut:
    tenant_id = actor.session.tenant_id
    row = await _invoice(db, tenant_id, invoice_id, lock=True)
    existing = await db.scalar(
        select(FinancePayment).where(
            FinancePayment.tenant_id == tenant_id,
            FinancePayment.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        _replayed(existing.invoice_id == row.id and existing.amount_paise == data.amount_paise)
        response.status_code = 200
        return await _invoice_out(db, row)
    await ensure_open(db, tenant_id, data.paid_on)
    due = await _due(db, row)
    if data.amount_paise > due:
        raise ApiError("over_payment", "This payment is more than the amount still due.", 422)
    if due <= 0:
        raise ApiError("settled", "This invoice has nothing left to pay.", 422)
    db.add(
        FinancePayment(
            tenant_id=tenant_id,
            invoice_id=row.id,
            amount_paise=data.amount_paise,
            method=data.method,
            reference=data.reference.strip(),
            paid_on=data.paid_on,
            recorded_by_name=actor.user.name,
            idempotency_key=idempotency_key,
        )
    )
    await db.flush()
    audit.record(
        db,
        "finance.payment_recorded",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"invoice": row.number, "amount_paise": data.amount_paise, "method": data.method},
    )
    return await _invoice_out(db, row)


@router.post("/invoices/{invoice_id}/credit-notes", response_model=InvoiceOut, status_code=201)
async def raise_credit_note(
    invoice_id: int,
    data: CreditNoteIn,
    actor: Billing,
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=80)],
) -> InvoiceOut:
    tenant_id = actor.session.tenant_id
    row = await _invoice(db, tenant_id, invoice_id, lock=True)
    existing = await db.scalar(
        select(FinanceCreditNote).where(
            FinanceCreditNote.tenant_id == tenant_id,
            FinanceCreditNote.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        _replayed(
            existing.invoice_id == row.id
            and existing.amount_paise == data.amount_paise
            and existing.kind == data.kind
        )
        response.status_code = 200
        return await _invoice_out(db, row)
    await ensure_open(db, tenant_id, data.noted_on)
    notes = await _notes_of(db, row.id)
    if data.kind == "write-off":
        left = await _due(db, row)
        if data.amount_paise > left:
            raise ApiError(
                "over_write_off",
                "A write-off cannot be more than what the customer still owes.",
                422,
            )
    else:
        left = row.total_paise - _credited(notes, pending=True)
        if data.amount_paise > left:
            raise ApiError(
                "over_credit",
                "A credit note cannot be more than the invoice total left to credit.",
                422,
            )
    await one_at_a_time(db, tenant_id, "credit-note")
    count = await db.scalar(
        select(func.count())
        .select_from(FinanceCreditNote)
        .where(FinanceCreditNote.tenant_id == tenant_id)
    )
    prefix = "WO" if data.kind == "write-off" else "CN"
    note = FinanceCreditNote(
        tenant_id=tenant_id,
        invoice_id=row.id,
        number=f"{prefix}-{row.invoice_date.year}-{101 + (count or 0):04d}",
        kind=data.kind,
        amount_paise=data.amount_paise,
        reason=data.reason.strip(),
        status="pending",
        noted_on=data.noted_on,
        ticket_ref=data.ticket_ref,
        created_by=actor.user.id,
        created_by_name=actor.user.name,
        idempotency_key=idempotency_key,
    )
    db.add(note)
    await db.flush()
    audit.record(
        db,
        "finance.credit_note_raised",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"note": note.number, "kind": data.kind, "amount_paise": data.amount_paise},
    )
    # Workflows that start on a discount or refund (flagging it to the owner, for one) run now.
    from janus_api.business.service import enqueue_event

    await enqueue_event(db, tenant_id, "credit_note_raised", {"credit_note_id": note.id})
    return await _invoice_out(db, row)


@router.post("/credit-notes/{note_id}/approve", response_model=InvoiceOut)
async def approve_credit_note(note_id: int, actor: Billing, db: Db, request: Request) -> InvoiceOut:
    tenant_id = actor.session.tenant_id
    note = await _credit_note(db, tenant_id, note_id)
    if note.status != "pending":
        raise ApiError("not_pending", "Only a pending credit note can be approved.", 409)
    if note.created_by == actor.user.id:
        raise ApiError(
            "self_approval", "The person who raised a credit note cannot approve it.", 403
        )
    note.status = "approved"
    note.approved_by_name = actor.user.name
    await db.flush()
    audit.record(
        db,
        "finance.credit_note_approved",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"note": note.number},
    )
    return await _invoice_out(db, await _invoice(db, tenant_id, note.invoice_id))


@router.post("/credit-notes/{note_id}/reject", response_model=InvoiceOut)
async def reject_credit_note(
    note_id: int, data: RejectIn, actor: Billing, db: Db, request: Request
) -> InvoiceOut:
    tenant_id = actor.session.tenant_id
    note = await _credit_note(db, tenant_id, note_id)
    if note.status != "pending":
        raise ApiError("not_pending", "Only a pending credit note can be rejected.", 409)
    if note.created_by == actor.user.id:
        raise ApiError(
            "self_approval", "The person who raised a credit note cannot reject it.", 403
        )
    note.status = "rejected"
    note.rejected_by_name = actor.user.name
    note.rejected_reason = data.reason.strip()
    await db.flush()
    audit.record(
        db,
        "finance.credit_note_rejected",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"note": note.number},
    )
    return await _invoice_out(db, await _invoice(db, tenant_id, note.invoice_id))
