"""The periods the Portfolio reports on, and rupee amounts as the API sends them.

Date and period math delegates to core/calendar.py so it respects the tenant's fiscal_year_start
and timezone. The defaults (April, Asia/Kolkata) match the original hard-coded behavior.
"""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from janus_api.core import calendar as cal
from janus_api.portfolio import schemas

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()

DEFAULT_TZ = "Asia/Kolkata"
DEFAULT_FY_START = "04-01"


def today_ist() -> date:
    return cal.today_in(DEFAULT_TZ)


def months_in(start: date, end: date) -> Decimal:
    """How many calendar months the days come to, for scaling a monthly figure such as payroll: a
    whole month is exactly 1 (November's salaries are one month's, not 30 / 30.44 of it), and
    part of a month is its share of that month's days. Mirrored by monthsIn in companies.ts."""
    total = Decimal(0)
    day = start
    while day <= end:
        last_of_month = cal.month_end(day)
        last = min(end, last_of_month)
        total += Decimal((last - day).days + 1) / Decimal(last_of_month.day)
        day = last + timedelta(days=1)
    return total


def _months_back(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 - months
    return date(index // 12, index % 12 + 1, 1)


def period_for(
    key: str, today: date, fiscal_year_start: str = DEFAULT_FY_START
) -> schemas.Period:
    """The period to date, and the same number of days at the start of the period before it.

    Quarters and years follow the tenant's fiscal year (default: 1 April). Comparing to date
    against the same days before keeps a half-finished month from looking like a fall.
    """
    fm = int(fiscal_year_start.split("-")[0])

    if key == "week":
        start = today - timedelta(days=6)
        before = start - timedelta(days=7)
        label = "Last 7 days"
    elif key == "fy":
        start = cal.fy_start_date(today, fm)
        before = cal.fy_start_date(start - timedelta(days=1), fm)
        # A label people read ("FY 2026-27"); cal.fy_key ("FY2026-27") is the machine key.
        label = f"FY {start.year}-{str(start.year + 1)[2:]}"
    elif key == "quarter":
        start = cal.quarter_start(today, fm)
        before = _months_back(start, 3)
        q = cal.quarter_of(today, fm)
        last_month_of_q = (start.month + 2 - 1) % 12  # 0-indexed for MONTHS
        label = f"Q{q} ({MONTHS[start.month - 1]}-{MONTHS[last_month_of_q]})"
    else:
        start = cal.month_start(today)
        before = _months_back(start, 1)
        label = f"{MONTHS[start.month - 1]} {start.year}"

    elapsed = (today - start).days + 1
    return schemas.Period(
        key=key,
        label=label,
        start=start.isoformat(),
        end=today.isoformat(),
        previousStart=before.isoformat(),
        previousEnd=(min(before + timedelta(days=elapsed), start) - timedelta(days=1)).isoformat(),
    )


def rupees(value: Decimal | int, *, paise: bool = False) -> str:
    """An amount as a rupee string with two decimals: 1250 paise as "12.50"."""
    amount = Decimal(value) / 100 if paise else Decimal(value)
    return str(amount.quantize(Decimal("0.01")))


def inr(value: str | Decimal | int | None) -> str:
    """Rupees the way the Portfolio page writes them: ₹12,500, ₹4.2L, ₹1.3Cr."""
    amount = Decimal(value or 0)
    if amount < 0 and inr(-amount) != "₹0":
        return f"−{inr(-amount)}"
    for size, unit in ((Decimal(10**7), "Cr"), (Decimal(10**5), "L")):
        if abs(amount) >= size:
            return f"₹{(amount / size).quantize(Decimal('0.1'), ROUND_HALF_UP).normalize():f}{unit}"
    whole = int(amount.quantize(Decimal(1), ROUND_HALF_UP))
    digits = str(abs(whole))
    head, tail = digits[:-3], digits[-3:]
    groups = [head[max(0, end - 2) : end] for end in range(len(head), 0, -2)][::-1]
    return f"₹{'-' if whole < 0 else ''}{','.join([*groups, tail]) if head else tail}"
