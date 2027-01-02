"""The monthly payroll run: each person's pay for the days worked and the deductions India's rules
make from it, kept as payslips so later months know what was paid and deducted.

Rules for FY 2025-26: pay is split 50% basic, 20% house rent allowance and the rest special
allowance; provident fund is 12% of basic up to ₹15,000; ESI 0.75% while the monthly salary is
₹21,000 or less; professional tax by the branch's state (Karnataka, Maharashtra); income tax
under the new regime with the ₹75,000 standard deduction, the section 87A rebate up to ₹12 lakh
with marginal relief, and 4% cess.

TDS is worked out the way an employer does it: the year's pay is projected (what was paid in
earlier months of the financial year, this month, and the current salary for the months left),
the year's tax on it is found, the TDS already deducted is taken off, and the rest is spread over
the months left. Earlier months of the year with no run in Janus count at the pay then in force,
with their share of the tax taken as deducted, and the payslip says so. Someone on the old regime
is not calculated: their TDS is left for the accountant, and the payslip says that too.

Days not paid come from HR's own records: approved leave of a type that is not paid, and days
marked absent with no leave for them. Expense claims HR approved are paid with the salary, and the
month's instalment of a loan is taken from it; neither changes the pay, its deductions or its tax.
"""

import hashlib
import math
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.hr.models import HrPayslip, HrRecord

PF_RATE = Decimal("0.12")
PF_WAGE_CEILING = 15000
ESI_RATE = Decimal("0.0075")
ESI_GROSS_LIMIT = 21000
STANDARD_DEDUCTION = 75000
REBATE_LIMIT = 1200000
CESS = Decimal("0.04")
SLABS = (
    (400000, Decimal(0)),
    (800000, Decimal("0.05")),
    (1200000, Decimal("0.10")),
    (1600000, Decimal("0.15")),
    (2000000, Decimal("0.20")),
    (2400000, Decimal("0.25")),
    (None, Decimal("0.30")),
)


def _round(value: Decimal | float) -> int:
    """Whole rupees, half up, as payslips show them."""
    return int(Decimal(str(value)).quantize(Decimal(1), rounding="ROUND_HALF_UP"))


def provident_fund(basic: int) -> int:
    return _round(min(basic, PF_WAGE_CEILING) * PF_RATE)


def esi(gross: int, salary: int) -> int:
    """`salary` is the full month's: a short month brings no higher salary under the limit."""
    return math.ceil(gross * ESI_RATE) if gross > 0 and salary <= ESI_GROSS_LIMIT else 0


def tax_state(branch: str) -> str | None:
    """The state whose professional tax a branch's people pay, where payroll has its rule."""
    place = branch.lower()
    if any(city in place for city in ("bengaluru", "bangalore", "mysuru", "mangaluru", "hubballi")):
        return "Karnataka"
    return "Maharashtra" if any(c in place for c in ("pune", "mumbai", "nagpur")) else None


def professional_tax(branch: str, gross: int, month: date) -> int:
    """Charged by the state, so it follows the branch; states without one charge nothing."""
    state = tax_state(branch)
    if state == "Karnataka":
        return 200 if gross >= 25000 else 0
    if state == "Maharashtra":
        if gross > 10000:
            return 300 if month.month == 2 else 200
        return 175 if gross > 7500 else 0
    return 0


def annual_income_tax(annual_gross: int) -> int:
    """The year's income tax under the new regime, in rupees."""
    taxable = max(0, annual_gross - STANDARD_DEDUCTION)
    tax, start = Decimal(0), 0
    for limit, rate in SLABS:
        top = taxable if limit is None else min(taxable, limit)
        if top > start:
            tax += (top - start) * rate
        if limit is None or taxable <= limit:
            break
        start = limit
    # Up to ₹12 lakh there is no tax; just above it the tax cannot exceed the income over the limit.
    tax = Decimal(0) if taxable <= REBATE_LIMIT else min(tax, Decimal(taxable - REBATE_LIMIT))
    return _round(tax * (1 + CESS))


def fy_start(month: date) -> date:
    return date(month.year if month.month >= 4 else month.year - 1, 4, 1)


def _next(month: date) -> date:
    return (month.replace(day=28) + timedelta(days=4)).replace(day=1)


def _last_day(month: date) -> date:
    return _next(month) - timedelta(days=1)


@dataclass
class Person:
    key: str
    name: str
    branch: str
    pan: str | None
    regime: str
    joined: date | None
    left: date | None
    salary_now: int
    history: list[tuple[date, int]] = field(default_factory=list)
    # The days not paid.
    unpaid: frozenset[date] = frozenset()
    uan: str | None = None
    bank: str | None = None

    def salary_for(self, month: date) -> int:
        """The monthly pay in force for a month, from the revision history where there is one."""
        if not self.history:
            return self.salary_now
        applicable = [pay for start, pay in self.history if start <= month]
        return applicable[-1] if applicable else self.history[0][1]

    def _span(self, month: date) -> tuple[date, date]:
        last = _last_day(month)
        return (
            max(month, self.joined) if self.joined else month,
            min(last, self.left) if self.left else last,
        )

    def unpaid_in(self, month: date) -> int:
        start, end = self._span(month)
        return sum(1 for day in self.unpaid if start <= day <= end)

    def days(self, month: date) -> tuple[int, int]:
        """(days paid, days in the month): those between joining and leaving, less the unpaid."""
        start, end = self._span(month)
        paid = (end - start).days + 1 - self.unpaid_in(month)
        return max(0, paid), _last_day(month).day

    def pay(self, month: date) -> int:
        paid, total = self.days(month)
        return _round(Decimal(self.salary_for(month)) * paid / total) if paid else 0


@dataclass(frozen=True)
class Slip:
    person: Person
    month: date
    paid_days: int
    total_days: int
    basic: int
    hra: int
    special: int
    pf: int
    esi: int
    pt: int
    tds: int | None
    note: str
    claims: int = 0
    loan: int = 0

    @property
    def gross(self) -> int:
        return self.basic + self.hra + self.special

    @property
    def net(self) -> int:
        return self.gross - self.pf - self.esi - self.pt - (self.tds or 0)


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


WEEK = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _month_of(day: date) -> date:
    return day.replace(day=1)


async def _unpaid_days(db: AsyncSession, tenant_id: int) -> dict[str, set[date]]:
    """Each person's days without pay, from approved leave and attendance."""
    rows = (
        await db.scalars(
            select(HrRecord).where(
                HrRecord.tenant_id == tenant_id,
                or_(
                    HrRecord.kind.in_(("leave", "config")),
                    (HrRecord.kind == "attendance") & (HrRecord.data["status"].astext == "absent"),
                ),
            )
        )
    ).all()
    settings: dict[str, Any] = {}
    closed: set[date] = set()
    for row in rows:
        value = row.data.get("value")
        if row.key == "operations.settings" and isinstance(value, dict):
            settings = value
        elif row.key == "operations.customHolidays" and isinstance(value, list):
            closed = {
                d for item in value if isinstance(item, dict) and (d := _date(item.get("date")))
            }
    types = settings.get("leaveTypes")
    unpaid_types = (
        {str(t.get("id")) for t in types if isinstance(t, dict) and t.get("paid") is False}
        if isinstance(types, list)
        else {"unpaid"}
    )
    week = set(settings.get("workWeek") or WEEK[:5])
    days: dict[str, set[date]] = {}
    covered: dict[str, set[date]] = {}
    for row in rows:
        if row.kind != "leave" or row.data.get("status") != "approved":
            continue
        start, end = _date(row.data.get("from")), _date(row.data.get("to"))
        if start is None or end is None or end < start or (end - start).days > 400:
            continue
        span = {start + timedelta(days=n) for n in range((end - start).days + 1)}
        covered.setdefault(row.subject, set()).update(span)
        if str(row.data.get("type")) in unpaid_types:
            own = days.setdefault(row.subject, set())
            own.update(d for d in span if WEEK[d.weekday()] in week and d not in closed)
            # A whole month away is a whole month without pay, weekly offs included.
            cursor = _month_of(start)
            while cursor <= end:
                if start <= cursor and _last_day(cursor) <= end:
                    own.update(d for d in span if _month_of(d) == cursor)
                cursor = _next(cursor)
    for row in rows:
        if row.kind == "attendance" and (day := _date(row.data.get("date"))):
            if day not in covered.get(row.subject, set()):
                days.setdefault(row.subject, set()).add(day)
    return days


def _bank(data: dict[str, Any]) -> str | None:
    """The bank as a payslip shows it: its name and the account's last four digits."""
    last = "".join(c for c in str(data.get("bankAccountLast4") or "") if c.isdigit())[-4:]
    name = str(data.get("bankName") or "").strip()[:60]
    return f"{name or 'Account'} ending {last}" if last else None


async def people(db: AsyncSession, tenant_id: int) -> list[Person]:
    """Everyone on the payroll, from HR's employee records and the exits HR has recorded."""
    rows = (
        await db.scalars(
            select(HrRecord).where(
                HrRecord.tenant_id == tenant_id, HrRecord.kind.in_(("employee", "exit"))
            )
        )
    ).all()
    left: dict[str, date] = {}
    for row in rows:
        if row.kind == "exit" and row.data.get("status") not in ("cancelled", "withdrawn"):
            day = _date(row.data.get("lastWorkingDay"))
            if day:
                left[str(row.data.get("employeeId") or row.subject)] = day
    unpaid = await _unpaid_days(db, tenant_id)
    out = []
    for row in rows:
        data = row.data
        if row.kind != "employee":
            continue
        key = str(data.get("id") or row.key)
        salary = int(Decimal(str(data.get("salaryMonthly") or 0)))
        if data.get("status") == "archived" and key not in left:
            continue
        history = sorted(
            (start, int(Decimal(str(item.get("salaryMonthly") or 0))))
            for item in data.get("salaryHistory") or []
            if isinstance(item, dict) and (start := _date(item.get("from")))
        )
        out.append(
            Person(
                key=key,
                name=str(data.get("name") or key),
                branch=str(data.get("branch") or data.get("location") or ""),
                pan=str(data["pan"]).upper() if data.get("pan") else None,
                regime="old" if str(data.get("taxRegime") or "").lower() == "old" else "new",
                joined=_date(data.get("joiningDate")),
                left=left.get(key),
                salary_now=salary,
                history=history,
                unpaid=frozenset(unpaid.get(key, ())),
                uan=str(data.get("uan") or "").strip()[:20] or None,
                bank=_bank(data),
            )
        )
    return sorted(out, key=lambda person: person.name.casefold())


def slip(person: Person, month: date, earlier: dict[date, tuple[int, int]]) -> Slip | None:
    """One person's payslip for a month. `earlier` holds (gross, TDS) of their payslips already
    run in this financial year, by month."""
    paid, total = person.days(month)
    fixed = person.pay(month)
    if not paid or fixed <= 0:
        return None
    basic, hra = _round(Decimal(fixed) * Decimal("0.5")), _round(Decimal(fixed) * Decimal("0.2"))
    special = fixed - basic - hra
    gross = fixed
    tds: int | None = None
    notes: list[str] = []
    if person.regime == "old":
        notes.append("Old tax regime: TDS is left for your accountant to work out.")
    else:
        start = fy_start(month)
        before: list[tuple[int, int | None]] = []
        cursor = start
        while cursor < month:
            if cursor in earlier:
                before.append(earlier[cursor])
            elif (pay := person.pay(cursor)) > 0:
                before.append((pay, None))
            cursor = _next(cursor)
        after: list[int] = []
        cursor = _next(month)
        while cursor < date(start.year + 1, 4, 1):
            if (pay := person.pay(cursor)) > 0:
                after.append(pay)
            cursor = _next(cursor)
        projected = sum(g for g, _ in before) + gross + sum(after)
        year_tax = annual_income_tax(projected)
        unrun = [g for g, t in before if t is None]
        assumed = sum(_round(Decimal(year_tax) * g / projected) for g in unrun) if projected else 0
        deducted = sum(t for _, t in before if t is not None) + assumed
        tds = max(0, _round(Decimal(year_tax - deducted) / (1 + len(after))))
        if unrun and year_tax:
            notes.append(
                f"{len(unrun)} earlier month{'' if len(unrun) == 1 else 's'} of this year had no "
                "payroll run in Janus; their share of the tax is taken as already deducted."
            )
    return Slip(
        person=person,
        month=month,
        paid_days=paid,
        total_days=total,
        basic=basic,
        hra=hra,
        special=special,
        pf=provident_fund(basic),
        esi=esi(gross, person.salary_for(month)),
        pt=professional_tax(person.branch, gross, month),
        tds=tds,
        note=" ".join(notes),
    )


async def _earlier(
    db: AsyncSession, tenant_id: int, month: date
) -> dict[str, dict[date, tuple[int, int]]]:
    rows = (
        await db.scalars(
            select(HrPayslip).where(
                HrPayslip.tenant_id == tenant_id,
                HrPayslip.month >= fy_start(month),
                HrPayslip.month < month,
            )
        )
    ).all()
    out: dict[str, dict[date, tuple[int, int]]] = {}
    for row in rows:
        out.setdefault(row.employee_key, {})[row.month] = (
            row.gross_paise // 100,
            (row.tds_paise or 0) // 100,
        )
    return out


async def stored(db: AsyncSession, tenant_id: int, month: date) -> list[HrPayslip]:
    return list(
        (
            await db.scalars(
                select(HrPayslip)
                .where(HrPayslip.tenant_id == tenant_id, HrPayslip.month == month)
                .order_by(HrPayslip.name)
            )
        ).all()
    )


@dataclass
class Month:
    """A month as it would be run now: its payslips, and which claims and loans they settle."""

    slips: list[Slip]
    claims: list[str]
    loans: dict[str, int]

    @property
    def digest(self) -> str:
        """Changes with any figure on any payslip, so what was approved is what gets locked."""
        text = repr(
            [
                (s.person.key, s.paid_days, s.gross, s.pf, s.esi, s.pt, s.tds, s.claims, s.loan)
                for s in self.slips
            ]
        )
        return hashlib.sha256((text + repr(sorted(self.claims))).encode()).hexdigest()


def rupees(value: Any) -> int:
    try:
        return _round(Decimal(str(value or 0)))
    except ArithmeticError:
        return 0


async def work_out(db: AsyncSession, tenant_id: int, month: date) -> Month:
    """The month's payslips as they would be run now, without keeping them."""
    earlier = await _earlier(db, tenant_id, month)
    rows = (
        await db.scalars(
            select(HrRecord)
            .where(
                HrRecord.tenant_id == tenant_id,
                or_(
                    (HrRecord.kind == "expense") & (HrRecord.data["status"].astext == "approved"),
                    (HrRecord.kind == "loan")
                    & HrRecord.data["status"].astext.in_(("disbursed", "repaying")),
                ),
            )
            .order_by(HrRecord.id)
        )
    ).all()
    out = Month([], [], {})
    for person in await people(db, tenant_id):
        made = slip(person, month, earlier.get(person.key, {}))
        if made is None:
            continue
        claims = loan = 0
        for row in rows:
            if row.subject != person.key:
                continue
            if row.kind == "expense":
                day = _date(row.data.get("submittedAt"))
                amount = rupees(row.data.get("amount"))
                if amount > 0 and (day is None or day <= _last_day(month)):
                    claims += amount
                    out.claims.append(row.key)
                continue
            # A loan is paid back from the month after it was given.
            given = _date(row.data.get("approvedAt"))
            left = rupees(row.data.get("amount")) - rupees(row.data.get("totalRepaid"))
            due = min(left, rupees(row.data.get("monthlyEmi")), max(0, made.net - loan))
            if due > 0 and (given is None or given < month):
                loan += due
                out.loans[row.key] = due
        out.slips.append(replace(made, claims=claims, loan=loan))
    return out


async def preview(db: AsyncSession, tenant_id: int, month: date) -> list[Slip]:
    return (await work_out(db, tenant_id, month)).slips


async def person_slip(
    db: AsyncSession, tenant_id: int, key: str, month: date, left: date
) -> Slip | None:
    """What a month would pay someone whose last day is `left`, for their final settlement."""
    earlier = await _earlier(db, tenant_id, month)
    for person in await people(db, tenant_id):
        if person.key == key:
            return slip(replace(person, left=left), month, earlier.get(key, {}))
    return None


async def keep(
    db: AsyncSession, tenant_id: int, month: date, user_id: int, slips: list[Slip]
) -> list[HrPayslip]:
    """Keeps the month's payslips (the caller has checked it has none)."""
    for item in slips:
        db.add(
            HrPayslip(
                tenant_id=tenant_id,
                month=month,
                employee_key=item.person.key,
                name=item.person.name,
                pan=item.person.pan,
                paid_days=item.paid_days,
                total_days=item.total_days,
                basic_paise=item.basic * 100,
                hra_paise=item.hra * 100,
                special_paise=item.special * 100,
                gross_paise=item.gross * 100,
                pf_paise=item.pf * 100,
                esi_paise=item.esi * 100,
                pt_paise=item.pt * 100,
                tds_paise=None if item.tds is None else item.tds * 100,
                net_paise=item.net * 100,
                note=item.note or None,
                unpaid_days=item.person.unpaid_in(month),
                claims_paise=item.claims * 100,
                loan_paise=item.loan * 100,
                uan=item.person.uan,
                bank=item.person.bank,
                run_by=user_id,
            )
        )
    await db.flush()
    return await stored(db, tenant_id, month)


@dataclass(frozen=True)
class Line:
    """A payslip as other modules see it, in whole rupees."""

    key: str
    name: str
    paid_days: int
    total_days: int
    gross: int
    pf: int
    esi: int
    pt: int
    tds: int | None
    net: int
    note: str
    basic: int = 0
    hra: int = 0
    special: int = 0
    unpaid_days: int = 0
    claims: int = 0
    loan: int = 0
    pan: str | None = None
    uan: str | None = None
    bank: str | None = None

    @property
    def payable(self) -> int:
        """What reaches the person's bank: the net pay, their claims, less the loan instalment."""
        return self.net + self.claims - self.loan


def line_of(item: Slip | HrPayslip) -> Line:
    if isinstance(item, Slip):
        return Line(
            key=item.person.key,
            name=item.person.name,
            paid_days=item.paid_days,
            total_days=item.total_days,
            gross=item.gross,
            pf=item.pf,
            esi=item.esi,
            pt=item.pt,
            tds=item.tds,
            net=item.net,
            note=item.note,
            basic=item.basic,
            hra=item.hra,
            special=item.special,
            unpaid_days=item.person.unpaid_in(item.month),
            claims=item.claims,
            loan=item.loan,
            pan=item.person.pan,
            uan=item.person.uan,
            bank=item.person.bank,
        )
    return Line(
        key=item.employee_key,
        name=item.name,
        paid_days=item.paid_days,
        total_days=item.total_days,
        gross=item.gross_paise // 100,
        pf=item.pf_paise // 100,
        esi=item.esi_paise // 100,
        pt=item.pt_paise // 100,
        tds=None if item.tds_paise is None else item.tds_paise // 100,
        net=item.net_paise // 100,
        note=item.note or "",
        basic=item.basic_paise // 100,
        hra=item.hra_paise // 100,
        special=item.special_paise // 100,
        unpaid_days=item.unpaid_days,
        claims=item.claims_paise // 100,
        loan=item.loan_paise // 100,
        pan=item.pan,
        uan=item.uan,
        bank=item.bank,
    )
