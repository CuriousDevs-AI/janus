"""Company calendar: periods, boundaries and keys from the tenant's fiscal year and timezone.

Every module that needs "this month", "this quarter" or "this FY" calls here instead of
hard-coding April/IST. The tenant's fiscal_year_start (MM-DD) and timezone are authoritative.
"""

from __future__ import annotations

import calendar as _cal
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True, slots=True)
class Period:
    key: str
    label: str
    start: date
    end: date
    kind: str  # "month", "quarter", "fy"


def _parse_fy_start(raw: str) -> tuple[int, int]:
    """Parse fiscal_year_start like '04-01' into (month, day)."""
    parts = raw.split("-")
    return int(parts[0]), int(parts[1])


def tz_for(timezone: str) -> ZoneInfo:
    return ZoneInfo(timezone)


def today_in(timezone: str) -> date:
    return datetime.now(tz_for(timezone)).date()


def now_in(timezone: str) -> datetime:
    return datetime.now(tz_for(timezone))


def month_start(d: date) -> date:
    return d.replace(day=1)


def month_end(d: date) -> date:
    return d.replace(day=_cal.monthrange(d.year, d.month)[1])


def month_boundaries(year: int, month: int, timezone: str) -> tuple[datetime, datetime]:
    """Timezone-aware start (00:00:00) and end (23:59:59.999999) of a calendar month."""
    tz = tz_for(timezone)
    last_day = _cal.monthrange(year, month)[1]
    start = datetime.combine(date(year, month, 1), time.min, tzinfo=tz)
    end = datetime.combine(date(year, month, last_day), time.max, tzinfo=tz)
    return start, end


def month_key(d: date) -> str:
    """'2026-11' for November 2026."""
    return f"{d.year}-{d.month:02d}"


def fy_start_date(d: date, fiscal_month: int) -> date:
    """The first day of the fiscal year that contains `d`."""
    if d.month >= fiscal_month:
        return date(d.year, fiscal_month, 1)
    return date(d.year - 1, fiscal_month, 1)


def fy_end_date(fy_start: date) -> date:
    """The last day of the fiscal year starting at `fy_start`."""
    if fy_start.month == 1:
        return date(fy_start.year, 12, 31)
    next_fy = date(fy_start.year + 1, fy_start.month, 1)
    return next_fy - timedelta(days=1)


def fy_key(fy_start: date) -> str:
    """'FY2026-27' for a year starting April 2026."""
    end_year = fy_start.year + 1 if fy_start.month > 1 else fy_start.year
    return f"FY{fy_start.year}-{str(end_year)[2:]}"


def quarter_of(d: date, fiscal_month: int) -> int:
    """1-based quarter within the fiscal year (Q1 is the first quarter after FY start)."""
    offset = (d.month - fiscal_month) % 12
    return offset // 3 + 1


def quarter_start(d: date, fiscal_month: int) -> date:
    """First day of the fiscal quarter containing `d`."""
    q = quarter_of(d, fiscal_month)
    q_month = ((fiscal_month - 1) + (q - 1) * 3) % 12 + 1
    q_year = fy_start_date(d, fiscal_month).year
    if q_month < fiscal_month:
        q_year += 1
    return date(q_year, q_month, 1)


def quarter_end(d: date, fiscal_month: int) -> date:
    """Last day of the fiscal quarter containing `d`."""
    qs = quarter_start(d, fiscal_month)
    # Advance 3 months
    m = qs.month + 2
    y = qs.year
    if m > 12:
        m -= 12
        y += 1
    return date(y, m, _cal.monthrange(y, m)[1])


def quarter_key(d: date, fiscal_month: int) -> str:
    """'FY2027-Q3' for the third quarter of FY2027."""
    fy = fy_start_date(d, fiscal_month)
    q = quarter_of(d, fiscal_month)
    return f"{fy_key(fy)}-Q{q}"


def current_period(
    kind: str, fiscal_year_start: str = "04-01", timezone: str = "Asia/Kolkata"
) -> Period:
    """The current month, quarter or FY for the tenant."""
    fm, _ = _parse_fy_start(fiscal_year_start)
    d = today_in(timezone)
    if kind == "month":
        s = month_start(d)
        e = month_end(d)
        label = f"{_cal.month_abbr[s.month]} {s.year}"
        return Period(key=month_key(s), label=label, start=s, end=e, kind="month")
    if kind == "quarter":
        s = quarter_start(d, fm)
        e = quarter_end(d, fm)
        label = quarter_key(d, fm)
        return Period(key=label, label=label, start=s, end=e, kind="quarter")
    # FY
    s = fy_start_date(d, fm)
    e = fy_end_date(s)
    label = fy_key(s)
    return Period(key=label, label=label, start=s, end=e, kind="fy")


def period_containing(
    d: date, kind: str, fiscal_year_start: str = "04-01"
) -> Period:
    """The period (month/quarter/fy) that contains a given date."""
    fm, _ = _parse_fy_start(fiscal_year_start)
    if kind == "month":
        s = month_start(d)
        e = month_end(d)
        label = f"{_cal.month_abbr[s.month]} {s.year}"
        return Period(key=month_key(s), label=label, start=s, end=e, kind="month")
    if kind == "quarter":
        s = quarter_start(d, fm)
        e = quarter_end(d, fm)
        label = quarter_key(d, fm)
        return Period(key=label, label=label, start=s, end=e, kind="quarter")
    s = fy_start_date(d, fm)
    e = fy_end_date(s)
    label = fy_key(s)
    return Period(key=label, label=label, start=s, end=e, kind="fy")


def previous_period(p: Period, fiscal_year_start: str = "04-01") -> Period:
    """The period just before `p`."""
    return period_containing(p.start - timedelta(days=1), p.kind, fiscal_year_start)


def next_period(p: Period, fiscal_year_start: str = "04-01") -> Period:
    """The period just after `p`."""
    return period_containing(p.end + timedelta(days=1), p.kind, fiscal_year_start)


def parse_period_key(key: str, fiscal_year_start: str = "04-01") -> Period:
    """Parse a period key like '2026-11', 'FY2027-Q3', 'FY2026-27' back into a Period."""
    fm, _ = _parse_fy_start(fiscal_year_start)
    if key.startswith("FY") and "-Q" in key:
        # Quarter: FY2027-Q3
        fy_part, q_part = key.split("-Q")
        fy_year = int(fy_part[2:])
        q = int(q_part)
        fy_s = date(fy_year, fm, 1)
        q_month = ((fm - 1) + (q - 1) * 3) % 12 + 1
        q_year = fy_s.year
        if q_month < fm:
            q_year += 1
        d = date(q_year, q_month, 15)
        return period_containing(d, "quarter", fiscal_year_start)
    if key.startswith("FY"):
        # FY: FY2026-27
        fy_year = int(key[2:6])
        fy_s = date(fy_year, fm, 1)
        return period_containing(fy_s, "fy", fiscal_year_start)
    # Month: 2026-11
    parts = key.split("-")
    d = date(int(parts[0]), int(parts[1]), 15)
    return period_containing(d, "month", fiscal_year_start)
