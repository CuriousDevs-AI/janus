"""What Finance tells other modules about one company: what customers owe, what is owed to
suppliers, money in and out over a period, and what waits for a decision. Amounts are in paise.

Other modules read Finance through these functions, never its tables. Each runs under the
company's own context (the caller sets it), so row-level security applies.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Date,
    Numeric,
    Select,
    SQLColumnExpression,
    String,
    and_,
    cast,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.names import document_key, party_key
from janus_api.finance.models import (
    FinanceBankLine,
    FinanceBill,
    FinanceBillPayment,
    FinanceCreditNote,
    FinanceDebitNote,
    FinanceExpense,
    FinanceFundRequest,
    FinanceHistoryCustomer,
    FinanceHistoryMonth,
    FinanceInvoice,
    FinancePayment,
    FinancePayrollPosting,
    FinancePettyCashTopUp,
)
from janus_api.org import overview as org


@dataclass(frozen=True)
class Money:
    receivable: int
    overdue: int
    overdue_invoices: int
    # What is overdue by how late it is: 1-30 days, 31-60 days, over 60 days.
    late_0_30: int
    late_31_60: int
    late_over_60: int
    payable: int
    # Unpaid bills past their due date, and those due from today to 7 days on: no bill is in both.
    payable_late: int
    payable_due_this_week: int
    # Still unpaid more than nine months after the invoice date: for an exporter, the time FEMA
    # allows for export money to come in.
    unpaid_9_months: int
    unpaid_9_months_invoices: int
    # Whole months since the oldest of those invoices was raised.
    unpaid_oldest_months: int = 0


@dataclass(frozen=True)
class Flow:
    invoiced: int
    collected: int
    # Invoices raised in the span, leaving out opening balances: the number of bills a store cut.
    invoices: int


def months_before(day: date, months: int) -> date:
    """The same day `months` earlier, or the month's last day where that month is shorter."""
    index = day.year * 12 + day.month - 1 - months
    year, month = index // 12, index % 12 + 1
    following = date(year + month // 12, month % 12 + 1, 1)
    return min(
        day.replace(year=year, month=month, day=1) + timedelta(days=day.day - 1),
        following - timedelta(days=1),
    )


def _paid_and_credited(tenant_id: int) -> tuple[Any, Any]:
    """Per invoice, what was paid and what approved credit notes took off (a pending note does
    not reduce what is owed yet): subqueries with invoice_id and paise."""
    paid = (
        select(FinancePayment.invoice_id, func.sum(FinancePayment.amount_paise).label("paise"))
        .where(FinancePayment.tenant_id == tenant_id)
        .group_by(FinancePayment.invoice_id)
        .subquery()
    )
    credited = (
        select(
            FinanceCreditNote.invoice_id, func.sum(FinanceCreditNote.amount_paise).label("paise")
        )
        .where(FinanceCreditNote.tenant_id == tenant_id, FinanceCreditNote.status == "approved")
        .group_by(FinanceCreditNote.invoice_id)
        .subquery()
    )
    return paid, credited


async def money(db: AsyncSession, tenant_id: int, today: date) -> Money:
    """What customers owe and what is owed to suppliers.

    An approved credit note reduces what a customer owes, and an approved debit note what is owed on
    a bill; a pending one does not yet.
    """
    paid, credited = _paid_and_credited(tenant_id)
    invoices = (
        await db.execute(
            select(
                FinanceInvoice.due_date,
                FinanceInvoice.invoice_date,
                FinanceInvoice.total_paise
                - func.coalesce(paid.c.paise, 0)
                - func.coalesce(credited.c.paise, 0),
            )
            .outerjoin(paid, paid.c.invoice_id == FinanceInvoice.id)
            .outerjoin(credited, credited.c.invoice_id == FinanceInvoice.id)
            .where(FinanceInvoice.tenant_id == tenant_id)
        )
    ).all()
    receivable = overdue = count = old = old_count = 0
    oldest: date | None = None
    buckets = [0, 0, 0]
    nine_months_ago = months_before(today, 9)
    for due, raised, balance in invoices:
        balance = int(balance)
        if balance <= 0:
            continue
        receivable += balance
        if raised < nine_months_ago:
            old += balance
            old_count += 1
            oldest = raised if oldest is None or raised < oldest else oldest
        late = (today - due).days
        if late > 0:
            overdue += balance
            count += 1
            buckets[0 if late <= 30 else 1 if late <= 60 else 2] += balance
    bill_paid = (
        select(FinanceBillPayment.bill_id, func.sum(FinanceBillPayment.amount_paise).label("paise"))
        .where(FinanceBillPayment.tenant_id == tenant_id)
        .group_by(FinanceBillPayment.bill_id)
        .subquery()
    )
    debited = (
        select(FinanceDebitNote.bill_id, func.sum(FinanceDebitNote.amount_paise).label("paise"))
        .where(FinanceDebitNote.tenant_id == tenant_id, FinanceDebitNote.status == "approved")
        .group_by(FinanceDebitNote.bill_id)
        .subquery()
    )
    bills = (
        await db.execute(
            select(
                FinanceBill.due_date,
                # Owed to the supplier: the bill less its TDS, which goes to the government, and
                # less what approved debit notes took off.
                FinanceBill.amount_paise
                - FinanceBill.tds_paise
                - func.coalesce(debited.c.paise, 0)
                - func.coalesce(bill_paid.c.paise, 0),
            )
            .outerjoin(bill_paid, bill_paid.c.bill_id == FinanceBill.id)
            .outerjoin(debited, debited.c.bill_id == FinanceBill.id)
            .where(FinanceBill.tenant_id == tenant_id)
        )
    ).all()
    week = today + timedelta(days=7)
    return Money(
        receivable=receivable,
        overdue=overdue,
        overdue_invoices=count,
        late_0_30=buckets[0],
        late_31_60=buckets[1],
        late_over_60=buckets[2],
        payable=sum(max(0, int(balance)) for _, balance in bills),
        payable_late=sum(max(0, int(balance)) for due, balance in bills if due < today),
        payable_due_this_week=sum(
            max(0, int(balance)) for due, balance in bills if today <= due <= week
        ),
        unpaid_9_months=old,
        unpaid_9_months_invoices=old_count,
        unpaid_oldest_months=_whole_months(oldest, today) if oldest else 0,
    )


async def _figures(db: AsyncSession, *queries: Select[Any]) -> Sequence[Any]:
    """Several one-value queries in one round trip: the Portfolio reads these for every company
    and period, and one query each would be a long row of round trips."""
    return (await db.execute(select(*(query.scalar_subquery() for query in queries)))).one()


def _whole_months(start: date, end: date) -> int:
    return (end.year - start.year) * 12 + end.month - start.month - (end.day < start.day)


async def flow(db: AsyncSession, tenant_id: int, start: date, end: date) -> Flow:
    """Invoiced and collected between two days, both included."""
    invoiced, collected, raised = await _figures(
        db,
        select(func.coalesce(func.sum(FinanceInvoice.total_paise), 0)).where(
            FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.invoice_date.between(start, end)
        ),
        select(func.coalesce(func.sum(FinancePayment.amount_paise), 0)).where(
            FinancePayment.tenant_id == tenant_id, FinancePayment.paid_on.between(start, end)
        ),
        select(func.count(FinanceInvoice.id)).where(
            FinanceInvoice.tenant_id == tenant_id,
            FinanceInvoice.opening.is_(False),
            FinanceInvoice.invoice_date.between(start, end),
        ),
    )
    return Flow(
        invoiced=int(invoiced or 0), collected=int(collected or 0), invoices=int(raised or 0)
    )


async def pending_approvals(db: AsyncSession, tenant_id: int, reader: int) -> dict[str, int]:
    """Fund requests the reader may decide (not their own, nor one they already approved as the
    owner; the owner's step only for an Owner, or on a request an Owner raised), and credit notes
    waiting for a decision; of the credit notes, how many the reader raised (the person who raised
    one may not decide it)."""
    owners = org.owner_ids(tenant_id)
    funds = await db.scalar(
        select(func.count(FinanceFundRequest.id)).where(
            FinanceFundRequest.tenant_id == tenant_id,
            FinanceFundRequest.requested_by != reader,
            or_(
                and_(
                    FinanceFundRequest.status == "pending",
                    or_(literal(reader).in_(owners), FinanceFundRequest.requested_by.in_(owners)),
                ),
                and_(
                    FinanceFundRequest.status == "awaiting_finance",
                    FinanceFundRequest.owner_approved_by.is_distinct_from(reader),
                ),
            ),
        )
    )
    credit_notes, raised = (
        await db.execute(
            select(
                func.count(FinanceCreditNote.id),
                func.count(FinanceCreditNote.id).filter(FinanceCreditNote.created_by == reader),
            ).where(FinanceCreditNote.tenant_id == tenant_id, FinanceCreditNote.status == "pending")
        )
    ).one()
    return {
        "funds": int(funds or 0),
        "credit_notes": int(credit_notes or 0),
        "credit_notes_raised": int(raised or 0),
    }


@dataclass(frozen=True)
class Books:
    """What the books say about a span of days, in paise."""

    # Invoiced before GST, less approved credit notes.
    net_sales: int
    # Supplier bills before the GST recorded in them, less approved debit notes, plus approved
    # write-offs.
    costs: int
    # Money that left the bank: supplier bill payments, expenses paid from the bank (with their
    # GST) and petty-cash top-ups.
    paid_out: int
    # Of it, what was paid against supplier bills.
    paid_suppliers: int


def _credit_before_gst() -> Any:
    """A credit note's amount before GST: its share of its invoice's taxable value."""
    return func.round(
        FinanceCreditNote.amount_paise
        * FinanceInvoice.taxable_paise.cast(Numeric)
        / func.nullif(FinanceInvoice.total_paise, 0)
    )


def _debit_before_gst() -> Any:
    """A debit note's amount before GST: its share of its bill's (finance/bills.py _before_gst)."""
    return func.round(
        FinanceDebitNote.amount_paise
        * (FinanceBill.amount_paise - FinanceBill.gst_paise).cast(Numeric)
        / FinanceBill.amount_paise
    )


def _bill_costs(tenant_id: int, start: date, end: date) -> Any:
    """Supplier bills before their recorded GST between two days, with approved debit notes taken
    off on their own day: a subquery with vendor, day and paise. An opening balance is no cost."""
    return union_all(
        select(
            FinanceBill.vendor.label("vendor"),
            FinanceBill.bill_date.label("day"),
            (FinanceBill.amount_paise - FinanceBill.gst_paise).cast(Numeric).label("paise"),
        ).where(
            FinanceBill.tenant_id == tenant_id,
            FinanceBill.opening.is_(False),
            FinanceBill.bill_date.between(start, end),
        ),
        select(FinanceBill.vendor, FinanceDebitNote.noted_on, -_debit_before_gst())
        .join(FinanceBill, FinanceBill.id == FinanceDebitNote.bill_id)
        .where(
            FinanceDebitNote.tenant_id == tenant_id,
            FinanceDebitNote.status == "approved",
            FinanceBill.opening.is_(False),
            FinanceDebitNote.noted_on.between(start, end),
        ),
    ).subquery()


async def books(db: AsyncSession, tenant_id: int, start: date, end: date) -> Books:
    """Sales, costs and money paid out between two days, both included."""
    billed = _bill_costs(tenant_id, start, end)
    taxable, credit_taxable, write_offs, bills, paid, topped = await _figures(
        db,
        select(func.coalesce(func.sum(FinanceInvoice.taxable_paise), 0)).where(
            FinanceInvoice.tenant_id == tenant_id,
            FinanceInvoice.opening.is_(False),
            FinanceInvoice.invoice_date.between(start, end),
        ),
        # Credit notes: the taxable share of each credit note is its amount times the invoice's
        # taxable/total ratio, so a ₹10,000 CN on a ₹1,18,000 invoice (₹1,00,000 taxable)
        # deducts ₹8,474.58 from net sales, not the full ₹10,000.  Write-offs use the raw amount
        # (they are a cost, not a sales adjustment).
        select(func.coalesce(func.sum(_credit_before_gst()), 0))
        .join(FinanceInvoice, FinanceInvoice.id == FinanceCreditNote.invoice_id)
        .where(
            FinanceCreditNote.tenant_id == tenant_id,
            FinanceCreditNote.status == "approved",
            FinanceCreditNote.kind == "credit",
            FinanceInvoice.opening.is_(False),
            FinanceCreditNote.noted_on.between(start, end),
        ),
        select(func.coalesce(func.sum(FinanceCreditNote.amount_paise), 0)).where(
            FinanceCreditNote.tenant_id == tenant_id,
            FinanceCreditNote.status == "approved",
            FinanceCreditNote.kind == "write-off",
            FinanceCreditNote.noted_on.between(start, end),
        ),
        select(func.coalesce(func.sum(billed.c.paise), 0)).select_from(billed),
        select(func.coalesce(func.sum(FinanceBillPayment.amount_paise), 0)).where(
            FinanceBillPayment.tenant_id == tenant_id,
            FinanceBillPayment.paid_on.between(start, end),
        ),
        select(func.coalesce(func.sum(FinancePettyCashTopUp.amount_paise), 0)).where(
            FinancePettyCashTopUp.tenant_id == tenant_id,
            FinancePettyCashTopUp.topped_on.between(start, end),
        ),
    )
    # Expenses outside vendor bills (travel, office, repairs) are entered before GST and are a cost
    # at that amount; one paid from the bank leaves it with its GST (petty cash left the bank when
    # it was topped up).
    spent = (
        await db.execute(
            select(
                FinanceExpense.amount_paise, FinanceExpense.gst_rate, FinanceExpense.paid_from
            ).where(
                FinanceExpense.tenant_id == tenant_id,
                FinanceExpense.spent_on.between(start, end),
            )
        )
    ).all()
    expenses = sum(row.amount_paise for row in spent)
    from_bank = sum(
        round(row.amount_paise * (100 + row.gst_rate) / 100)
        for row in spent
        if row.paid_from == "bank"
    )
    return Books(
        net_sales=int(taxable or 0) - int(credit_taxable or 0),
        costs=int(bills or 0) + int(write_offs or 0) + expenses,
        paid_out=int(paid or 0) + from_bank + int(topped or 0),
        paid_suppliers=int(paid or 0),
    )


async def sales_by_customer(
    db: AsyncSession, tenant_id: int, start: date, end: date
) -> dict[str, int]:
    """Invoiced before GST between two days, by customer: the company's name where the invoice
    has one, otherwise the person's."""
    name = func.coalesce(func.nullif(FinanceInvoice.customer_company, ""), FinanceInvoice.customer)
    rows = (
        await db.execute(
            select(name, func.sum(FinanceInvoice.taxable_paise))
            .where(
                FinanceInvoice.tenant_id == tenant_id,
                FinanceInvoice.opening.is_(False),
                FinanceInvoice.invoice_date.between(start, end),
            )
            .group_by(name)
        )
    ).all()
    return {str(customer): int(amount or 0) for customer, amount in rows}


async def costs_by_vendor(
    db: AsyncSession, tenant_id: int, start: date, end: date
) -> dict[str, int]:
    """Supplier bills before their recorded GST less approved debit notes, between two days, by
    vendor."""
    billed = _bill_costs(tenant_id, start, end)
    rows = (
        await db.execute(
            select(billed.c.vendor, func.sum(billed.c.paise)).group_by(billed.c.vendor)
        )
    ).all()
    return {str(vendor): int(amount or 0) for vendor, amount in rows}


@dataclass(frozen=True)
class DayMoney:
    """One day, in paise: sales before GST less credit notes, costs (supplier bills and expenses
    before GST, plus write-offs), and money collected from customers."""

    net_sales: int = 0
    costs: int = 0
    collected: int = 0


async def daily(db: AsyncSession, tenant_id: int, start: date, end: date) -> dict[date, DayMoney]:
    """The books day by day between two days, both included. Days with nothing are left out."""
    days: dict[date, dict[str, int]] = {}
    billed = _bill_costs(tenant_id, start, end)

    def add(rows: Any, key: str, sign: int = 1) -> None:
        for day, amount in rows:
            days.setdefault(day, {"net_sales": 0, "costs": 0, "collected": 0})[key] += sign * int(
                amount or 0
            )

    add(
        (
            await db.execute(
                select(FinanceInvoice.invoice_date, func.sum(FinanceInvoice.taxable_paise))
                .where(
                    FinanceInvoice.tenant_id == tenant_id,
                    FinanceInvoice.opening.is_(False),
                    FinanceInvoice.invoice_date.between(start, end),
                )
                .group_by(FinanceInvoice.invoice_date)
            )
        ).all(),
        "net_sales",
    )
    # As in books(): a credit note takes off its share before GST, a write-off is a cost in full.
    add(
        (
            await db.execute(
                select(FinanceCreditNote.noted_on, func.sum(_credit_before_gst()))
                .join(FinanceInvoice, FinanceInvoice.id == FinanceCreditNote.invoice_id)
                .where(
                    FinanceCreditNote.tenant_id == tenant_id,
                    FinanceCreditNote.status == "approved",
                    FinanceCreditNote.kind == "credit",
                    FinanceInvoice.opening.is_(False),
                    FinanceCreditNote.noted_on.between(start, end),
                )
                .group_by(FinanceCreditNote.noted_on)
            )
        ).all(),
        "net_sales",
        -1,
    )
    add(
        (
            await db.execute(
                select(FinanceCreditNote.noted_on, func.sum(FinanceCreditNote.amount_paise))
                .where(
                    FinanceCreditNote.tenant_id == tenant_id,
                    FinanceCreditNote.status == "approved",
                    FinanceCreditNote.kind == "write-off",
                    FinanceCreditNote.noted_on.between(start, end),
                )
                .group_by(FinanceCreditNote.noted_on)
            )
        ).all(),
        "costs",
    )
    add(
        (
            await db.execute(
                select(FinanceExpense.spent_on, func.sum(FinanceExpense.amount_paise))
                .where(
                    FinanceExpense.tenant_id == tenant_id,
                    FinanceExpense.spent_on.between(start, end),
                )
                .group_by(FinanceExpense.spent_on)
            )
        ).all(),
        "costs",
    )
    add(
        (
            await db.execute(select(billed.c.day, func.sum(billed.c.paise)).group_by(billed.c.day))
        ).all(),
        "costs",
    )
    add(
        (
            await db.execute(
                select(FinancePayment.paid_on, func.sum(FinancePayment.amount_paise))
                .where(
                    FinancePayment.tenant_id == tenant_id,
                    FinancePayment.paid_on.between(start, end),
                )
                .group_by(FinancePayment.paid_on)
            )
        ).all(),
        "collected",
    )
    return {day: DayMoney(**values) for day, values in days.items()}


@dataclass(frozen=True)
class Gst:
    """GST in the books for a span of days, in paise: charged on invoices, taken off by approved
    credit notes (their share of the invoice's GST; write-offs give no GST back), and recorded on
    supplier bills (less approved debit notes) and expenses, split into input credit and credit
    blocked under Section 17(5)."""

    output: int
    credit_notes: int
    input: int
    blocked: int
    # Supplier bills in the span recorded without their GST.
    bills_without_gst: int

    @property
    def net(self) -> int:
        """Output less credit notes and input credit, before credit carried in; below zero is
        credit left over."""
        return self.output - self.credit_notes - self.input


def _month_of(day: Any) -> Any:
    """The first of the day's month, as a date: date_trunc alone gives a timestamp with time
    zone, which reads as the evening before in UTC."""
    return cast(func.date_trunc("month", day), Date)


async def _gst_by_month(
    db: AsyncSession, tenant_id: int, start: date | None, end: date
) -> dict[date, Gst]:
    """The GST figures month by month, from `start` (or the first books) to `end`."""

    def span(column: Any) -> Any:
        return column <= end if start is None else column.between(start, end)

    figures: dict[date, dict[str, int]] = {}

    def add(month: date, **values: Any) -> None:
        row = figures.setdefault(
            month, {"output": 0, "credit": 0, "input": 0, "blocked": 0, "bare": 0}
        )
        for key, value in values.items():
            row[key] += int(value or 0)

    invoice_gst = FinanceInvoice.cgst_paise + FinanceInvoice.sgst_paise + FinanceInvoice.igst_paise
    month = _month_of(FinanceInvoice.invoice_date)
    for first, paise in (
        await db.execute(
            select(month, func.sum(invoice_gst))
            .where(
                FinanceInvoice.tenant_id == tenant_id,
                FinanceInvoice.opening.is_(False),
                span(FinanceInvoice.invoice_date),
            )
            .group_by(month)
        )
    ).all():
        add(first, output=paise)
    month = _month_of(FinanceCreditNote.noted_on)
    share = func.round(
        FinanceCreditNote.amount_paise
        * invoice_gst.cast(Numeric)
        / func.nullif(FinanceInvoice.total_paise, 0)
    )
    for first, paise in (
        await db.execute(
            select(month, func.sum(share))
            .join(FinanceInvoice, FinanceInvoice.id == FinanceCreditNote.invoice_id)
            .where(
                FinanceCreditNote.tenant_id == tenant_id,
                FinanceCreditNote.status == "approved",
                FinanceCreditNote.kind == "credit",
                FinanceInvoice.opening.is_(False),
                span(FinanceCreditNote.noted_on),
            )
            .group_by(month)
        )
    ).all():
        add(first, credit=paise)
    # Bills and expenses in one read. An expense is entered before GST, with its rate: the GST on it
    # is input credit, as on the company's own GST page.
    bill_month, spent_month = _month_of(FinanceBill.bill_date), _month_of(FinanceExpense.spent_on)
    noted_month = _month_of(FinanceDebitNote.noted_on)
    debit_gst = FinanceDebitNote.amount_paise - _debit_before_gst()
    for first, taken, blocked, bare in (
        await db.execute(
            union_all(
                select(
                    bill_month,
                    func.sum(FinanceBill.gst_paise).filter(FinanceBill.itc_blocked.is_(False)),
                    func.sum(FinanceBill.gst_paise).filter(FinanceBill.itc_blocked.is_(True)),
                    func.count(FinanceBill.id).filter(FinanceBill.gst_paise == 0),
                )
                .where(
                    FinanceBill.tenant_id == tenant_id,
                    FinanceBill.opening.is_(False),
                    span(FinanceBill.bill_date),
                )
                .group_by(bill_month),
                # An approved debit note gives back its share of the credit its bill took.
                select(
                    noted_month,
                    -func.sum(debit_gst).filter(FinanceBill.itc_blocked.is_(False)),
                    -func.sum(debit_gst).filter(FinanceBill.itc_blocked.is_(True)),
                    literal(0),
                )
                .join(FinanceBill, FinanceBill.id == FinanceDebitNote.bill_id)
                .where(
                    FinanceDebitNote.tenant_id == tenant_id,
                    FinanceDebitNote.status == "approved",
                    FinanceBill.opening.is_(False),
                    span(FinanceDebitNote.noted_on),
                )
                .group_by(noted_month),
                select(
                    spent_month,
                    func.round(
                        func.sum(FinanceExpense.amount_paise * FinanceExpense.gst_rate) / 100.0
                    ),
                    literal(0),
                    literal(0),
                )
                .where(FinanceExpense.tenant_id == tenant_id, span(FinanceExpense.spent_on))
                .group_by(spent_month),
            )
        )
    ).all():
        add(first, input=taken, blocked=blocked, bare=bare)
    return {
        day: Gst(
            output=row["output"],
            credit_notes=row["credit"],
            input=row["input"],
            blocked=row["blocked"],
            bills_without_gst=row["bare"],
        )
        for day, row in figures.items()
    }


def _carried(months: dict[date, Gst], before: date) -> int:
    """Input credit left over from the months before `before` (a month's first day), carried
    into it: each month's credit beyond its GST charged is used against the next month's."""
    carry = 0
    for first in sorted(month for month in months if month < before):
        carry = max(0, carry - months[first].net)
    return carry


NO_GST = Gst(output=0, credit_notes=0, input=0, blocked=0, bills_without_gst=0)


async def gst_recent(db: AsyncSession, tenant_id: int, today: date) -> tuple[int, Gst, Gst]:
    """Input credit carried into last month, last month's GST and this month's so far, from one
    pass over the books."""
    months = await _gst_by_month(db, tenant_id, None, today)
    this_start = today.replace(day=1)
    last_start = (this_start - timedelta(days=1)).replace(day=1)
    return (
        _carried(months, last_start),
        months.get(last_start, NO_GST),
        months.get(this_start, NO_GST),
    )


@dataclass(frozen=True)
class InvoiceRef:
    """One invoice, in paise, as another module needs it to match a bill to it."""

    number: str
    customer: str
    invoice_date: date
    due_date: date
    gst: int
    total: int


async def invoices_to(
    db: AsyncSession, tenant_id: int, names: list[str], since: date
) -> list[InvoiceRef]:
    """Invoices since a day to customers with one of these names (the customer's company, or the
    customer where no company is given), matched as `party_key` matches them."""
    wanted = {party_key(name) for name in names}
    party = func.coalesce(func.nullif(FinanceInvoice.customer_company, ""), FinanceInvoice.customer)
    recent = (
        FinanceInvoice.tenant_id == tenant_id,
        FinanceInvoice.opening.is_(False),
        FinanceInvoice.invoice_date >= since,
    )
    parties = [
        str(name)
        for name in (await db.scalars(select(party).where(*recent).distinct())).all()
        if party_key(str(name)) in wanted
    ]
    if not parties:
        return []
    rows = await db.execute(
        select(
            FinanceInvoice.number,
            party,
            FinanceInvoice.invoice_date,
            FinanceInvoice.due_date,
            FinanceInvoice.cgst_paise + FinanceInvoice.sgst_paise + FinanceInvoice.igst_paise,
            FinanceInvoice.total_paise,
        )
        .where(*recent, party.in_(parties))
        .order_by(FinanceInvoice.invoice_date.desc(), FinanceInvoice.id.desc())
        .limit(500)
    )
    return [
        InvoiceRef(
            number=number,
            customer=customer,
            invoice_date=day,
            due_date=due,
            gst=int(gst),
            total=int(total),
        )
        for number, customer, day, due, gst, total in rows.all()
    ]


@dataclass(frozen=True)
class BillMatch:
    """The buyer's bill for a supplier invoice: Janus's bill number, and whether it was found by
    the invoice number (or only by the same amount within a few days of the invoice)."""

    number: str
    by_number: bool


# A bill for the same amount this many days either side of an invoice is probably it.
PROBABLE_DAYS = 10


async def bills_for_invoices(
    db: AsyncSession, tenant_id: int, vendor: str, invoices: list[InvoiceRef]
) -> dict[str, BillMatch]:
    """Of these invoices from one supplier, those already recorded as bills, by invoice number
    without case or separators, or else by the same amount within PROBABLE_DAYS of the invoice;
    each bill is matched to one invoice only. Keyed by the supplier's invoice number."""
    if not invoices:
        return {}
    vendors = [
        str(name)
        for name in (
            await db.scalars(
                select(FinanceBill.vendor)
                .where(FinanceBill.tenant_id == tenant_id, FinanceBill.opening.is_(False))
                .distinct()
            )
        ).all()
        if party_key(str(name)) == party_key(vendor)
    ]
    if not vendors:
        return {}
    first = min(invoice.invoice_date for invoice in invoices) - timedelta(days=PROBABLE_DAYS)
    bills = (
        await db.execute(
            select(
                FinanceBill.number,
                FinanceBill.vendor_bill_no,
                FinanceBill.bill_date,
                FinanceBill.amount_paise,
            ).where(
                FinanceBill.tenant_id == tenant_id,
                FinanceBill.opening.is_(False),
                FinanceBill.vendor.in_(vendors),
                FinanceBill.bill_date >= first,
            )
        )
    ).all()
    found: dict[str, BillMatch] = {}
    used: set[str] = set()
    by_key = {document_key(str(row.vendor_bill_no)): row for row in bills}
    for invoice in invoices:
        row = by_key.get(document_key(invoice.number))
        if row is not None:
            found[invoice.number] = BillMatch(number=str(row.number), by_number=True)
            used.add(str(row.number))
    for invoice in invoices:
        if invoice.number in found:
            continue
        near = sorted(
            (
                row
                for row in bills
                if str(row.number) not in used
                and int(row.amount_paise) == invoice.total
                and abs((row.bill_date - invoice.invoice_date).days) <= PROBABLE_DAYS
            ),
            key=lambda row: abs((row.bill_date - invoice.invoice_date).days),
        )
        if len(near) == 1:
            found[invoice.number] = BillMatch(number=str(near[0].number), by_number=False)
            used.add(str(near[0].number))
    return found


async def payroll_posted(
    db: AsyncSession, tenant_id: int, start: date, end: date
) -> dict[date, int]:
    """Salaries posted for the months that fall between two days, in paise, by month."""
    rows = await db.execute(
        select(FinancePayrollPosting.month, FinancePayrollPosting.amount_paise).where(
            FinancePayrollPosting.tenant_id == tenant_id,
            FinancePayrollPosting.month.between(start.replace(day=1), end),
        )
    )
    return {month: int(amount) for month, amount in rows.all()}


@dataclass(frozen=True)
class AccountCash:
    account: str
    # The balance after the newest line that gives one, in paise; None without a balance column.
    balance: int | None
    as_of: date


@dataclass(frozen=True)
class Cash:
    accounts: list[AccountCash]
    # Money out less money in over the 90 days before the newest line, per month, in paise;
    # zero or less when more came in than went out.
    monthly_burn: int


async def cash(db: AsyncSession, tenant_id: int) -> Cash | None:
    """Cash in the bank from imported statements; None when none was imported."""
    accounts = list(
        await db.scalars(
            select(FinanceBankLine.account)
            .where(FinanceBankLine.tenant_id == tenant_id)
            .group_by(FinanceBankLine.account)
            .order_by(FinanceBankLine.account)
        )
    )
    if not accounts:
        return None
    found: list[AccountCash] = []
    newest = date.min
    for account in accounts:
        line = (
            await db.execute(
                select(FinanceBankLine.balance_paise, FinanceBankLine.line_date)
                .where(
                    FinanceBankLine.tenant_id == tenant_id,
                    FinanceBankLine.account == account,
                    FinanceBankLine.balance_paise.is_not(None),
                )
                .order_by(FinanceBankLine.line_date.desc(), FinanceBankLine.position.desc())
                .limit(1)
            )
        ).first()
        last_day = await db.scalar(
            select(func.max(FinanceBankLine.line_date)).where(
                FinanceBankLine.tenant_id == tenant_id, FinanceBankLine.account == account
            )
        )
        newest = max(newest, last_day or date.min)
        found.append(
            AccountCash(
                account=account,
                balance=int(line[0]) if line else None,
                as_of=line[1] if line else (last_day or date.min),
            )
        )
    net = await db.scalar(
        select(func.coalesce(func.sum(FinanceBankLine.amount_paise), 0)).where(
            FinanceBankLine.tenant_id == tenant_id,
            FinanceBankLine.line_date > newest - timedelta(days=90),
        )
    )
    return Cash(accounts=found, monthly_burn=round(-int(net or 0) / 3))


async def history(
    db: AsyncSession, tenant_id: int, start: date, end: date
) -> dict[date, tuple[int, int]]:
    """Imported months between two days: (sales, costs) in paise, by the month's first day."""
    rows = await db.execute(
        select(
            FinanceHistoryMonth.month,
            FinanceHistoryMonth.sales_paise,
            FinanceHistoryMonth.costs_paise,
        ).where(
            FinanceHistoryMonth.tenant_id == tenant_id,
            FinanceHistoryMonth.month.between(start.replace(day=1), end),
        )
    )
    return {month: (int(sales), int(costs)) for month, sales, costs in rows.all()}


@dataclass(frozen=True)
class Tds:
    """TDS deducted between two days, in paise: from supplier bills (by bill date) and from salaries
    posted for months in the span."""

    on_bills: int
    on_salaries: int
    # Bills in the span with TDS, by section: {"194C": paise}.
    by_section: dict[str, int]


async def tds(db: AsyncSession, tenant_id: int, start: date, end: date) -> Tds:
    sections = {
        str(section): int(paise)
        for section, paise in (
            await db.execute(
                select(FinanceBill.tds_section, func.sum(FinanceBill.tds_paise))
                .where(
                    FinanceBill.tenant_id == tenant_id,
                    FinanceBill.opening.is_(False),
                    FinanceBill.bill_date.between(start, end),
                    FinanceBill.tds_paise > 0,
                )
                .group_by(FinanceBill.tds_section)
            )
        ).all()
    }
    salaries = await db.scalar(
        select(func.coalesce(func.sum(FinancePayrollPosting.tds_paise), 0)).where(
            FinancePayrollPosting.tenant_id == tenant_id,
            FinancePayrollPosting.month.between(start.replace(day=1), end),
        )
    )
    return Tds(on_bills=sum(sections.values()), on_salaries=int(salaries or 0), by_section=sections)


async def customer_months(
    db: AsyncSession, tenant_id: int, start: date, end: date
) -> tuple[dict[str, dict[date, int]], bool]:
    """Sales before GST by customer and month between two days, in paise: from invoices, and from
    imported customer history for months with no invoices in Janus. Also says whether any imported
    month was used."""
    name = func.coalesce(func.nullif(FinanceInvoice.customer_company, ""), FinanceInvoice.customer)
    month = func.date_trunc("month", FinanceInvoice.invoice_date)
    out: dict[str, dict[date, int]] = {}
    own: set[date] = set()
    for customer, first, paise in (
        await db.execute(
            select(name, month, func.sum(FinanceInvoice.taxable_paise))
            .where(
                FinanceInvoice.tenant_id == tenant_id,
                FinanceInvoice.opening.is_(False),
                FinanceInvoice.invoice_date.between(start, end),
            )
            .group_by(name, month)
        )
    ).all():
        day = first.date() if hasattr(first, "date") else first
        own.add(day)
        out.setdefault(str(customer), {})[day] = int(paise or 0)
    used = False
    for customer, day, paise in (
        await db.execute(
            select(
                FinanceHistoryCustomer.customer,
                FinanceHistoryCustomer.month,
                FinanceHistoryCustomer.sales_paise,
            ).where(
                FinanceHistoryCustomer.tenant_id == tenant_id,
                FinanceHistoryCustomer.month.between(start.replace(day=1), end),
            )
        )
    ).all():
        if day in own:
            continue
        used = True
        bucket = out.setdefault(str(customer), {})
        bucket[day] = bucket.get(day, 0) + int(paise)
    return out, used


def invoice_bills() -> ColumnElement[bool]:
    """True where an invoice still bills its deal: approved credit notes do not cover all of it.
    The one meaning of "invoiced" for a deal, on its quote, in CRM's uninvoiced list, Finance's
    deal picker and the owner's "won, not invoiced". A write-off (bad debt) is not counted: the
    sale was billed, only not paid."""
    credited = (
        select(func.coalesce(func.sum(FinanceCreditNote.amount_paise), 0))
        .where(
            FinanceCreditNote.invoice_id == FinanceInvoice.id,
            FinanceCreditNote.status == "approved",
            FinanceCreditNote.kind == "credit",
        )
        .scalar_subquery()
    )
    return credited < FinanceInvoice.total_paise


async def invoiced_deals(db: AsyncSession, tenant_id: int) -> set[str]:
    """The CRM deals an invoice still bills (`invoice_bills`), by id."""
    rows = await db.scalars(
        select(FinanceInvoice.deal_ref).where(
            FinanceInvoice.tenant_id == tenant_id,
            FinanceInvoice.deal_ref.is_not(None),
            invoice_bills(),
        )
    )
    return {str(ref) for ref in rows if ref}


def deal_invoiced(tenant_id: int, deal_id: SQLColumnExpression[int]) -> ColumnElement[bool]:
    """True where an invoice still bills a CRM deal (by id), see `invoice_bills`."""
    return (
        select(FinanceInvoice.id)
        .where(
            FinanceInvoice.tenant_id == tenant_id,
            FinanceInvoice.deal_ref == cast(deal_id, String),
            invoice_bills(),
        )
        .exists()
    )


async def deal_invoice(db: AsyncSession, tenant_id: int, deal_id: int) -> str | None:
    """The number of the latest invoice that still bills this deal (`invoice_bills`)."""
    number: str | None = await db.scalar(
        select(FinanceInvoice.number)
        .where(
            FinanceInvoice.tenant_id == tenant_id,
            FinanceInvoice.deal_ref == str(deal_id),
            invoice_bills(),
        )
        .order_by(FinanceInvoice.id.desc())
        .limit(1)
    )
    return number


async def invoices_for_quotes(
    db: AsyncSession, tenant_id: int, quote_deals: dict[int, int]
) -> dict[int, tuple[int, str]]:
    """The invoice that bills each of these CRM quotes (quote id -> its deal id), as (invoice id,
    number): the one raised from the quote, else one that still bills its deal (`invoice_bills`).
    A quote's own invoice stays its invoice when credited in full (it can't be raised again from
    the quote), unless a later invoice bills the deal."""
    if not quote_deals:
        return {}
    live = invoice_bills()
    rows = await db.execute(
        select(
            FinanceInvoice.quote_id,
            FinanceInvoice.deal_ref,
            FinanceInvoice.id,
            FinanceInvoice.number,
            live.label("live"),
        )
        .where(
            FinanceInvoice.tenant_id == tenant_id,
            or_(
                FinanceInvoice.quote_id.in_(quote_deals),
                and_(
                    FinanceInvoice.deal_ref.in_({str(d) for d in quote_deals.values()}),
                    live,
                ),
            ),
        )
        .order_by(FinanceInvoice.id)
    )
    by_quote: dict[int, tuple[int, str]] = {}
    credited_quote: dict[int, tuple[int, str]] = {}
    by_deal: dict[str, tuple[int, str]] = {}
    for quote_id, deal_ref, invoice_id, number, is_live in rows.all():
        if quote_id in quote_deals:
            own = by_quote if is_live else credited_quote
            own[int(quote_id)] = (int(invoice_id), str(number))
        if deal_ref and is_live:
            by_deal.setdefault(str(deal_ref), (int(invoice_id), str(number)))
    out: dict[int, tuple[int, str]] = {}
    for quote_id, deal_id in quote_deals.items():
        invoice = (
            by_quote.get(quote_id) or by_deal.get(str(deal_id)) or credited_quote.get(quote_id)
        )
        if invoice:
            out[quote_id] = invoice
    return out


@dataclass(frozen=True)
class AccountInvoice:
    id: int
    number: str
    invoice_date: date
    due_date: date
    total: int
    due: int


@dataclass(frozen=True)
class CustomerAccount:
    """What one customer was invoiced, paid and still owes, in paise, and their latest invoices."""

    invoices: int
    invoiced: int
    paid: int
    credited: int
    due: int
    overdue: int
    overdue_invoices: int
    oldest_overdue_days: int
    last_invoice_on: date | None
    latest: list[AccountInvoice]


ACCOUNT_LATEST = 10


async def customer_account(
    db: AsyncSession,
    tenant_id: int,
    deal_refs: set[str],
    names: list[str],
    today: date,
    contact_id: int | None = None,
) -> CustomerAccount | None:
    """One CRM customer's invoices: those linked to them by id, and, among invoices not yet linked
    to anyone, those raised from one of their deals or to their company or name (as `party_key`
    matches names). An invoice linked to another customer is never theirs, even at the same
    company. None when nothing matches. Opening balances count, since the customer owes them too."""
    wanted = {party_key(name) for name in names if name.strip()}
    party = func.coalesce(func.nullif(FinanceInvoice.customer_company, ""), FinanceInvoice.customer)
    parties = [
        str(name)
        for name in (
            await db.scalars(select(party).where(FinanceInvoice.tenant_id == tenant_id).distinct())
        ).all()
        if wanted and party_key(str(name)) in wanted
    ]
    unlinked = []
    if parties:
        unlinked.append(party.in_(parties))
    if deal_refs:
        unlinked.append(FinanceInvoice.deal_ref.in_(sorted(deal_refs)))
    matches = []
    if contact_id is not None:
        matches.append(FinanceInvoice.contact_id == contact_id)
    if unlinked:
        matches.append(and_(FinanceInvoice.contact_id.is_(None), or_(*unlinked)))
    if not matches:
        return None
    paid, credited = _paid_and_credited(tenant_id)
    rows = (
        await db.execute(
            select(
                FinanceInvoice.id,
                FinanceInvoice.number,
                FinanceInvoice.invoice_date,
                FinanceInvoice.due_date,
                FinanceInvoice.total_paise,
                func.coalesce(paid.c.paise, 0),
                func.coalesce(credited.c.paise, 0),
            )
            .outerjoin(paid, paid.c.invoice_id == FinanceInvoice.id)
            .outerjoin(credited, credited.c.invoice_id == FinanceInvoice.id)
            .where(FinanceInvoice.tenant_id == tenant_id, or_(*matches))
            .order_by(FinanceInvoice.invoice_date.desc(), FinanceInvoice.id.desc())
        )
    ).all()
    if not rows:
        return None
    invoiced = paid_total = credited_total = due_total = overdue = overdue_count = oldest = 0
    latest: list[AccountInvoice] = []
    for row_id, number, raised, due_on, total, paid_paise, credited_paise in rows:
        balance = max(0, int(total) - int(paid_paise) - int(credited_paise))
        invoiced += int(total)
        paid_total += int(paid_paise)
        credited_total += int(credited_paise)
        due_total += balance
        late = (today - due_on).days
        if balance > 0 and late > 0:
            overdue += balance
            overdue_count += 1
            oldest = max(oldest, late)
        if len(latest) < ACCOUNT_LATEST:
            latest.append(
                AccountInvoice(
                    id=int(row_id),
                    number=str(number),
                    invoice_date=raised,
                    due_date=due_on,
                    total=int(total),
                    due=balance,
                )
            )
    return CustomerAccount(
        invoices=len(rows),
        invoiced=invoiced,
        paid=paid_total,
        credited=credited_total,
        due=due_total,
        overdue=overdue,
        overdue_invoices=overdue_count,
        oldest_overdue_days=oldest,
        last_invoice_on=rows[0][2],
        latest=latest,
    )


@dataclass(frozen=True)
class UnpaidInvoice:
    id: int
    number: str
    # The person billed, and their company when the invoice names one ("" otherwise).
    customer: str
    company: str
    due_date: date
    due: int


@dataclass(frozen=True)
class Unpaid:
    """Invoices still owed, oldest due date first: how many in all and the first `limit`."""

    count: int
    invoices: list[UnpaidInvoice]


async def unpaid_invoices(db: AsyncSession, tenant_id: int, limit: int) -> Unpaid:
    """The invoices customers still owe on (as `money` counts them), oldest due date first."""
    paid, credited = _paid_and_credited(tenant_id)
    balance = (
        FinanceInvoice.total_paise
        - func.coalesce(paid.c.paise, 0)
        - func.coalesce(credited.c.paise, 0)
    )
    rows = (
        await db.execute(
            select(
                FinanceInvoice.id,
                FinanceInvoice.number,
                FinanceInvoice.customer,
                FinanceInvoice.customer_company,
                FinanceInvoice.due_date,
                balance,
                func.count().over(),
            )
            .outerjoin(paid, paid.c.invoice_id == FinanceInvoice.id)
            .outerjoin(credited, credited.c.invoice_id == FinanceInvoice.id)
            .where(FinanceInvoice.tenant_id == tenant_id, balance > 0)
            .order_by(FinanceInvoice.due_date, FinanceInvoice.id)
            .limit(limit)
        )
    ).all()
    return Unpaid(
        count=int(rows[0][6]) if rows else 0,
        invoices=[
            UnpaidInvoice(
                id=int(row_id),
                number=str(number),
                customer=str(customer),
                company=str(company or ""),
                due_date=due_on,
                due=int(due),
            )
            for row_id, number, customer, company, due_on, due, _ in rows
        ],
    )


async def receivable_on(db: AsyncSession, tenant_id: int, day: date) -> int:
    """What customers owed at the end of a day, in paise: each invoice raised by then, less what
    was paid and the approved credit notes dated by then, counted only while still unpaid (as
    `money` counts what is owed today)."""
    paid = (
        select(FinancePayment.invoice_id, func.sum(FinancePayment.amount_paise).label("paise"))
        .where(FinancePayment.tenant_id == tenant_id, FinancePayment.paid_on <= day)
        .group_by(FinancePayment.invoice_id)
        .subquery()
    )
    credited = (
        select(
            FinanceCreditNote.invoice_id, func.sum(FinanceCreditNote.amount_paise).label("paise")
        )
        .where(
            FinanceCreditNote.tenant_id == tenant_id,
            FinanceCreditNote.status == "approved",
            FinanceCreditNote.noted_on <= day,
        )
        .group_by(FinanceCreditNote.invoice_id)
        .subquery()
    )
    balances = (
        await db.execute(
            select(
                FinanceInvoice.total_paise
                - func.coalesce(paid.c.paise, 0)
                - func.coalesce(credited.c.paise, 0)
            )
            .outerjoin(paid, paid.c.invoice_id == FinanceInvoice.id)
            .outerjoin(credited, credited.c.invoice_id == FinanceInvoice.id)
            .where(FinanceInvoice.tenant_id == tenant_id, FinanceInvoice.invoice_date <= day)
        )
    ).scalars()
    return sum(max(0, int(b)) for b in balances)
