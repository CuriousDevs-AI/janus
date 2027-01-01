"""Vendor bills on the server, held in paise.

A bill raised for a purchase order is checked against the goods received on that order (the
three-way match). It can be paid only when it matches, so the screen cannot pay a bill the goods
do not support. A payment locks its bill, checks what is still owed, and writes its audit row in
the same transaction. A debit note, once someone else approves it, comes off what is owed. Every
endpoint needs billing:manage.
"""

from collections.abc import Iterable, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit import service as audit
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.numbering import one_at_a_time
from janus_api.finance.models import FinanceBill, FinanceBillPayment, FinanceDebitNote
from janus_api.finance.numbers import next_in_series
from janus_api.operations import service as operations
from janus_api.operations.overview import stock_value
from janus_api.org.overview import company_today
from janus_api.rules.service import ensure_open, rules_for

router = APIRouter(prefix="/v1/finance", tags=["Finance"])
Billing = Annotated[Actor, Depends(require("billing:manage"))]

MAX_PAISE = 10**15
MIN_TOLERANCE_PAISE = 50
PaymentMethod = Literal["UPI", "Bank transfer", "Cash", "Cheque"]


class BillCreate(BaseModel):
    vendor: str = Field(min_length=2, max_length=160)
    vendor_bill_no: str = Field(min_length=2, max_length=80)
    bill_date: date
    due_date: date
    amount_paise: int = Field(gt=0, le=MAX_PAISE)
    # The GST inside the amount, when the supplier's bill shows it.
    gst_paise: int = Field(default=0, ge=0, le=MAX_PAISE)
    # TDS deducted from the bill and paid to the government, and its section (194C, 194J…).
    tds_paise: int = Field(default=0, ge=0, le=MAX_PAISE)
    tds_section: str | None = Field(default=None, pattern=r"^[0-9]{3}[A-Z]{0,3}(\([a-z0-9]+\))?$")
    po_key: str | None = Field(default=None, max_length=64)
    # Its GST cannot be taken as input credit (Section 17(5): food, cars, personal use).
    itc_blocked: bool = False

    @model_validator(mode="after")
    def gst_within_amount(self) -> "BillCreate":
        if self.gst_paise >= self.amount_paise:
            raise ValueError("The GST must be less than the bill's amount.")
        if self.tds_paise >= self.amount_paise - self.gst_paise:
            raise ValueError("The TDS must be less than the bill before GST.")
        if self.tds_paise and not self.tds_section:
            raise ValueError("Say which section the TDS is under, such as 194C.")
        return self


class BillPaymentIn(BaseModel):
    amount_paise: int = Field(gt=0, le=MAX_PAISE)
    method: PaymentMethod
    reference: str = Field(min_length=3, max_length=80)
    paid_on: date


class BillPaymentOut(BaseModel):
    id: str
    amount_paise: int
    method: str
    reference: str
    paid_on: date
    recorded_by: str


class DebitNoteIn(BaseModel):
    amount_paise: int = Field(gt=0, le=MAX_PAISE)
    reason: str = Field(min_length=3, max_length=300)


class DebitNoteReject(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


class DebitNoteOut(BaseModel):
    id: str
    number: str
    amount_paise: int
    # Its share of the bill before GST: what it takes off costs. The rest comes off input tax.
    before_gst_paise: int
    reason: str
    status: str
    noted_on: date
    created_by: str
    decided_by: str | None
    rejected_reason: str | None


class BillOut(BaseModel):
    id: str
    number: str
    vendor: str
    vendor_bill_no: str
    bill_date: date
    due_date: date
    amount_paise: int
    tds_paise: int = 0
    tds_section: str | None = None
    # An opening balance from before Janus, not a cost.
    opening: bool = False
    gst_paise: int = 0
    itc_blocked: bool = False
    po_key: str | None
    match: str
    paid_paise: int
    # Taken off by approved debit notes.
    debited_paise: int = 0
    due_paise: int
    created_by: str
    payments: list[BillPaymentOut]
    debit_notes: list[DebitNoteOut] = []


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _match(bill_paise: int, received_paise: int, tolerance_percent: Decimal) -> str:
    """The three-way match: the bill against the goods received on its order."""
    if received_paise <= 0:
        return "goods not received"
    tolerance = max(MIN_TOLERANCE_PAISE, _round(Decimal(received_paise) * tolerance_percent / 100))
    if abs(bill_paise - received_paise) <= tolerance:
        return "matched"
    if bill_paise > received_paise:
        return "bill above goods received"
    return "goods above bill"


def _before_gst(row: FinanceBill, paise: int) -> int:
    """A debit note's amount before GST: its share of its bill's, as the vendor's credit note."""
    return _round(Decimal(paise) * (row.amount_paise - row.gst_paise) / row.amount_paise)


def _debited(notes: Iterable[FinanceDebitNote], *statuses: str) -> int:
    return sum(note.amount_paise for note in notes if note.status in statuses)


def _match_of(
    row: FinanceBill,
    notes: Iterable[FinanceDebitNote],
    order: operations.ReceivedOrder | None,
    tolerance_percent: Decimal,
) -> str:
    """The bill before GST, less its approved debit notes, against its order's goods. A note for
    goods that never came brings a held bill down to what did, and frees it to be paid."""
    if row.po_key is None or order is None:
        return "no order"
    billed = row.amount_paise - row.gst_paise - _before_gst(row, _debited(notes, "approved"))
    return _match(billed, order.received_paise, tolerance_percent)


def _out(
    row: FinanceBill,
    payments: Sequence[FinanceBillPayment],
    notes: Sequence[FinanceDebitNote],
    match: str,
) -> BillOut:
    paid = sum(payment.amount_paise for payment in payments)
    debited = _debited(notes, "approved")
    return BillOut(
        id=str(row.id),
        number=row.number,
        vendor=row.vendor,
        vendor_bill_no=row.vendor_bill_no,
        bill_date=row.bill_date,
        due_date=row.due_date,
        amount_paise=row.amount_paise,
        gst_paise=row.gst_paise,
        itc_blocked=row.itc_blocked,
        tds_paise=row.tds_paise,
        tds_section=row.tds_section,
        opening=row.opening,
        po_key=row.po_key,
        match=match,
        paid_paise=paid,
        debited_paise=debited,
        # The supplier is paid the bill less the TDS, which goes to the government, and less what
        # approved debit notes took off.
        due_paise=max(0, row.amount_paise - row.tds_paise - debited - paid),
        created_by=row.created_by_name,
        payments=[
            BillPaymentOut(
                id=str(payment.id),
                amount_paise=payment.amount_paise,
                method=payment.method,
                reference=payment.reference,
                paid_on=payment.paid_on,
                recorded_by=payment.recorded_by_name,
            )
            for payment in payments
        ],
        debit_notes=[
            DebitNoteOut(
                id=str(note.id),
                number=note.number,
                amount_paise=note.amount_paise,
                before_gst_paise=_before_gst(row, note.amount_paise),
                reason=note.reason,
                status=note.status,
                noted_on=note.noted_on,
                created_by=note.created_by_name,
                decided_by=note.decided_by_name,
                rejected_reason=note.rejected_reason,
            )
            for note in notes
        ],
    )


async def _notes_of(db: AsyncSession, bill_ids: list[int]) -> dict[int, list[FinanceDebitNote]]:
    found: dict[int, list[FinanceDebitNote]] = {}
    for note in await db.scalars(
        select(FinanceDebitNote)
        .where(FinanceDebitNote.bill_id.in_(bill_ids))
        .order_by(FinanceDebitNote.id)
    ):
        found.setdefault(note.bill_id, []).append(note)
    return found


async def _bill_out(db: Db, row: FinanceBill) -> BillOut:
    payments = (
        await db.scalars(
            select(FinanceBillPayment)
            .where(FinanceBillPayment.bill_id == row.id)
            .order_by(FinanceBillPayment.id)
        )
    ).all()
    notes = (await _notes_of(db, [row.id])).get(row.id, [])
    return _out(row, payments, notes, await _current_match(db, row, notes))


async def _current_match(db: Db, row: FinanceBill, notes: Sequence[FinanceDebitNote]) -> str:
    if row.po_key is None:
        return "no order"
    order = await operations.received_order(db, row.tenant_id, row.po_key)
    rules = await rules_for(db, row.tenant_id)
    return _match_of(row, notes, order, rules.match_tolerance_percent)


async def _bill(db: Db, tenant_id: int, bill_id: int, *, lock: bool = False) -> FinanceBill:
    query = select(FinanceBill).where(FinanceBill.tenant_id == tenant_id, FinanceBill.id == bill_id)
    if lock:
        query = query.with_for_update()
    row = await db.scalar(query)
    if row is None:
        raise ApiError("not_found", "Bill not found.", 404)
    return row


async def _due(db: Db, row: FinanceBill, debited: int) -> int:
    """What is still owed on a bill, in paise, after `debited` is taken off it."""
    paid = await db.scalar(
        select(func.coalesce(func.sum(FinanceBillPayment.amount_paise), 0)).where(
            FinanceBillPayment.bill_id == row.id
        )
    )
    return row.amount_paise - row.tds_paise - debited - int(paid or 0)


@router.get("/bills", response_model=list[BillOut])
async def list_bills(
    actor: Billing,
    db: Db,
    limit: int = 200,
    after_id: int = 0,
) -> list[BillOut]:
    return await bill_page(db, actor.session.tenant_id, limit, after_id)


async def bill_page(db: AsyncSession, tenant_id: int, limit: int, after_id: int) -> list[BillOut]:
    """A page of the company's bills, newest first, with their payments. Also read by the
    Portfolio, for those who see a shared company's money."""
    limit = min(max(limit, 1), 500)
    query = (
        select(FinanceBill)
        .where(FinanceBill.tenant_id == tenant_id)
        .order_by(FinanceBill.id.desc())
        .limit(limit)
    )
    if after_id:
        query = query.where(FinanceBill.id < after_id)
    rows = list((await db.scalars(query)).all())
    if not rows:
        return []
    ids = [row.id for row in rows]
    # Batch-load payments for all bills in one query.
    all_payments = (
        await db.scalars(
            select(FinanceBillPayment)
            .where(FinanceBillPayment.bill_id.in_(ids))
            .order_by(FinanceBillPayment.id)
        )
    ).all()
    payments_by_bill: dict[int, list[FinanceBillPayment]] = {}
    for payment in all_payments:
        payments_by_bill.setdefault(payment.bill_id, []).append(payment)
    # Batch-load PO matches for bills with a po_key.
    po_keys = [row.po_key for row in rows if row.po_key is not None]
    orders = {}
    if po_keys:
        for key in po_keys:
            order = await operations.received_order(db, tenant_id, key)
            if order is not None:
                orders[key] = order
    rules = await rules_for(db, tenant_id) if po_keys else None
    notes_by_bill = await _notes_of(db, ids)
    result: list[BillOut] = []
    for row in rows:
        notes = notes_by_bill.get(row.id, [])
        match = (
            _match_of(row, notes, orders.get(row.po_key), rules.match_tolerance_percent)
            if row.po_key is not None and rules
            else "no order"
        )
        result.append(_out(row, payments_by_bill.get(row.id, []), notes, match))
    return result


@router.post("/bills", response_model=BillOut, status_code=201)
async def record_bill(
    data: BillCreate,
    actor: Billing,
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=80)],
) -> BillOut:
    tenant_id = actor.session.tenant_id
    if data.due_date < data.bill_date:
        raise ApiError("due_before_bill", "The due date cannot be before the bill date.", 422)
    await one_at_a_time(db, tenant_id, "bill")
    existing = await db.scalar(
        select(FinanceBill).where(
            FinanceBill.tenant_id == tenant_id, FinanceBill.idempotency_key == idempotency_key
        )
    )
    if existing is not None:
        response.status_code = 200
        return await _bill_out(db, existing)
    order = None
    if data.po_key is not None:
        order = await operations.received_order(db, tenant_id, data.po_key)
        if order is None:
            raise ApiError("po_not_found", "The purchase order was not found.", 422)
        net = data.amount_paise - data.gst_paise
        if _match(net, order.received_paise, Decimal(0)) == "goods not received":
            raise ApiError(
                "goods_not_received",
                f"No goods have been received against {order.number} yet.",
                422,
            )
    await ensure_open(db, tenant_id, data.bill_date)
    number = await next_in_series(db, tenant_id, FinanceBill, "BILL", 101)
    row = FinanceBill(
        tenant_id=tenant_id,
        number=f"BILL-{data.bill_date.year}-{number:04d}",
        vendor=data.vendor.strip(),
        vendor_bill_no=data.vendor_bill_no.strip(),
        bill_date=data.bill_date,
        due_date=data.due_date,
        amount_paise=data.amount_paise,
        gst_paise=data.gst_paise,
        itc_blocked=data.itc_blocked,
        tds_paise=data.tds_paise,
        tds_section=data.tds_section,
        po_key=data.po_key,
        created_by=actor.user.id,
        created_by_name=actor.user.name,
        idempotency_key=idempotency_key,
    )
    db.add(row)
    await db.flush()
    audit.record(
        db,
        "finance.bill_recorded",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"bill": row.number, "amount_paise": data.amount_paise, "vendor": row.vendor[:160]},
    )
    return await _bill_out(db, row)


class BlockedCreditIn(BaseModel):
    blocked: bool


@router.put("/bills/{bill_id}/blocked-credit", response_model=BillOut)
async def set_blocked_credit(
    bill_id: int, data: BlockedCreditIn, actor: Billing, db: Db, request: Request
) -> BillOut:
    """Marks whether a bill's GST is blocked credit, in an open period only, since it changes
    that month's GST."""
    tenant_id = actor.session.tenant_id
    row = await _bill(db, tenant_id, bill_id, lock=True)
    if row.opening:
        raise ApiError("opening_bill", "An opening balance has no GST credit of its own.", 422)
    await ensure_open(db, tenant_id, row.bill_date)
    if row.itc_blocked != data.blocked:
        row.itc_blocked = data.blocked
        await db.flush()
        audit.record(
            db,
            "finance.bill_credit_blocked" if data.blocked else "finance.bill_credit_unblocked",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            ip=request_ip(request),
            details={"bill": row.number, "gst_paise": row.gst_paise},
        )
    return await _bill_out(db, row)


@router.post("/bills/{bill_id}/payments", response_model=BillOut, status_code=201)
async def pay_bill(
    bill_id: int,
    data: BillPaymentIn,
    actor: Billing,
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=80)],
) -> BillOut:
    tenant_id = actor.session.tenant_id
    row = await _bill(db, tenant_id, bill_id, lock=True)
    existing = await db.scalar(
        select(FinanceBillPayment).where(
            FinanceBillPayment.tenant_id == tenant_id,
            FinanceBillPayment.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.bill_id != row.id or existing.amount_paise != data.amount_paise:
            raise ApiError(
                "idempotency_conflict",
                "This Idempotency-Key was used for a different request.",
                409,
            )
        response.status_code = 200
        return await _bill_out(db, row)
    notes = (await _notes_of(db, [row.id])).get(row.id, [])
    if row.po_key is not None:
        match = await _current_match(db, row, notes)
        if match != "matched":
            raise ApiError(
                "payment_held",
                f"Payment is held: {row.number} does not match its order yet ({match}).",
                422,
            )
    await ensure_open(db, tenant_id, data.paid_on)
    due = await _due(db, row, _debited(notes, "approved"))
    if data.amount_paise > due:
        raise ApiError(
            "over_payment", f"Payment is more than the {due} paise still owed on {row.number}.", 422
        )
    db.add(
        FinanceBillPayment(
            tenant_id=tenant_id,
            bill_id=row.id,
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
        "finance.bill_paid",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"bill": row.number, "amount_paise": data.amount_paise, "method": data.method},
    )
    return await _bill_out(db, row)


def _rupees(paise: int) -> str:
    return f"₹{paise / 100:,.2f}"


@router.post("/bills/{bill_id}/debit-notes", response_model=BillOut, status_code=201)
async def raise_debit_note(
    bill_id: int,
    data: DebitNoteIn,
    actor: Billing,
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=80)],
) -> BillOut:
    """Raises a debit note, dated today, for up to what is still owed on the bill and not already
    asked for by another waiting note."""
    tenant_id = actor.session.tenant_id
    row = await _bill(db, tenant_id, bill_id, lock=True)
    existing = await db.scalar(
        select(FinanceDebitNote).where(
            FinanceDebitNote.tenant_id == tenant_id,
            FinanceDebitNote.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        if existing.bill_id != row.id or existing.amount_paise != data.amount_paise:
            raise ApiError(
                "idempotency_conflict",
                "This Idempotency-Key was used for a different request.",
                409,
            )
        response.status_code = 200
        return await _bill_out(db, row)
    today = await company_today(db, tenant_id)
    await ensure_open(db, tenant_id, today)
    notes = (await _notes_of(db, [row.id])).get(row.id, [])
    left = await _due(db, row, _debited(notes, "approved", "pending"))
    if data.amount_paise > left:
        raise ApiError(
            "over_debit",
            f"Only {_rupees(max(0, left))} is left to take off {row.number}. Money a vendor pays"
            " back on a paid bill is a bank movement in Cash Flow.",
            422,
        )
    await one_at_a_time(db, tenant_id, "debit-note")
    number = await next_in_series(db, tenant_id, FinanceDebitNote, "DBN", 101)
    note = FinanceDebitNote(
        tenant_id=tenant_id,
        bill_id=row.id,
        number=f"DBN-{today.year}-{number:04d}",
        amount_paise=data.amount_paise,
        reason=data.reason.strip(),
        status="pending",
        noted_on=today,
        created_by=actor.user.id,
        created_by_name=actor.user.name,
        idempotency_key=idempotency_key,
    )
    db.add(note)
    await db.flush()
    audit.record(
        db,
        "finance.debit_note_raised",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"note": note.number, "bill": row.number, "amount_paise": note.amount_paise},
    )
    return await _bill_out(db, row)


async def _decide(
    db: Db, actor: Actor, note_id: int, verb: str
) -> tuple[FinanceBill, FinanceDebitNote]:
    """A waiting note and its bill, both locked (the bill first, as a payment does), for someone
    other than the person who raised it."""
    tenant_id = actor.session.tenant_id
    own = (FinanceDebitNote.tenant_id == tenant_id, FinanceDebitNote.id == note_id)
    bill_id = await db.scalar(select(FinanceDebitNote.bill_id).where(*own))
    if bill_id is None:
        raise ApiError("not_found", "Debit note not found.", 404)
    row = await _bill(db, tenant_id, bill_id, lock=True)
    note = (await db.scalars(select(FinanceDebitNote).where(*own).with_for_update())).one()
    if note.status != "pending":
        raise ApiError("not_pending", f"{note.number} is already {note.status}.", 409)
    if note.created_by == actor.user.id:
        raise ApiError("self_approval", f"Someone else must {verb} a debit note you raised.", 403)
    return row, note


@router.post("/debit-notes/{note_id}/approve", response_model=BillOut)
async def approve_debit_note(note_id: int, actor: Billing, db: Db, request: Request) -> BillOut:
    tenant_id = actor.session.tenant_id
    row, note = await _decide(db, actor, note_id, "approve")
    # It changes the figures of the month it is dated in.
    await ensure_open(db, tenant_id, note.noted_on)
    notes = (await _notes_of(db, [row.id])).get(row.id, [])
    left = await _due(db, row, _debited(notes, "approved"))
    if note.amount_paise > left:
        raise ApiError(
            "over_debit",
            f"Only {_rupees(max(0, left))} is still owed on {row.number}, less than this note."
            " Reject it and raise one for what is owed.",
            422,
        )
    note.status = "approved"
    note.decided_by_name = actor.user.name
    await db.flush()
    audit.record(
        db,
        "finance.debit_note_approved",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"note": note.number, "bill": row.number, "amount_paise": note.amount_paise},
    )
    return await _bill_out(db, row)


@router.post("/debit-notes/{note_id}/reject", response_model=BillOut)
async def reject_debit_note(
    note_id: int, data: DebitNoteReject, actor: Billing, db: Db, request: Request
) -> BillOut:
    row, note = await _decide(db, actor, note_id, "reject")
    note.status = "rejected"
    note.decided_by_name = actor.user.name
    note.rejected_reason = data.reason.strip()
    await db.flush()
    audit.record(
        db,
        "finance.debit_note_rejected",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={"note": note.number, "bill": row.number},
    )
    return await _bill_out(db, row)


class OrderLineOut(BaseModel):
    qty: float
    received: float
    rate_paise: int


class OrderOut(BaseModel):
    id: str
    number: str
    vendor: str
    booked_on: date
    lines: list[OrderLineOut]


class ItemCodeOut(BaseModel):
    name: str
    hsn: str


class GoodsOut(BaseModel):
    """What the books need from Operations: the orders a bill can be for, the items' HSN codes an
    invoice is offered, and the stock's value."""

    orders: list[OrderOut]
    items: list[ItemCodeOut]
    stock_value_paise: int


@router.get("/goods", response_model=GoodsOut)
async def goods(actor: Billing, db: Db) -> GoodsOut:
    """For people with Finance, who need no right to change stock to read this."""
    tenant_id = actor.session.tenant_id
    return GoodsOut(
        orders=[
            OrderOut(
                id=order.key,
                number=order.number,
                vendor=order.vendor,
                booked_on=order.booked_on,
                lines=[
                    OrderLineOut(
                        qty=float(line.qty), received=float(line.received), rate_paise=line.rate
                    )
                    for line in order.lines
                ],
            )
            for order in await operations.orders(db, tenant_id)
        ],
        items=[
            ItemCodeOut(name=name, hsn=hsn)
            for name, hsn in await operations.item_codes(db, tenant_id)
        ],
        stock_value_paise=_round(await stock_value(db, tenant_id)),
    )
