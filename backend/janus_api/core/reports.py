"""Reports in Janus Intelligence: the table (and chart) under an answer, and the period it covers.

Both chats (CRM & Sales, and Business) give the same shape, so the page draws, exports and keeps
them the same way. Every number in a report is worked out by Janus from the records; a model may
only choose which report to show and write the sentence above it.

Periods are read from the question in the company's days: today, yesterday, this or last week,
month, quarter or financial year (India's April to March unless the company counts its year from
another month), or a range ("from 1 Oct to 15 Nov"). A period still running is compared with the
same number of days at the start of the one before ("1 to 30 Nov against 1 to 30 Oct"), so half a
month never looks like a fall.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel

from janus_api.core import calendar as cal

ColumnType = Literal["text", "number", "money", "percent", "date"]
MAX_ROWS = 50
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
FULL_MONTHS = (
    "january february march april may june july august september october november december"
).split()


class ReportColumn(BaseModel):
    key: str
    label: str
    type: ColumnType = "text"


class ReportChart(BaseModel):
    """`x`: the column along the axis; `y`: the measure; `series`: more measures drawn beside it."""

    # "funnel": deal or lead stages in pipeline order (the report builder).
    type: Literal["bar", "line", "pie", "funnel"]
    x: str
    y: str
    series: list[str] | None = None


class ReportPeriod(BaseModel):
    label: str
    start: date
    end: date


class ReportCompare(BaseModel):
    """The same report for the period before, matched to this one's rows by `_key`. `columns` are
    the extra columns the page adds when "Compare with last period" is on."""

    period: ReportPeriod
    columns: list[ReportColumn]
    rows: list[dict[str, Any]]
    totals: dict[str, Any] | None = None


class Report(BaseModel):
    """A table under an answer. Rows hold each column's value by its key; `_key` names the row (to
    match the period before) and `_href` opens its record. Money is in rupees, before GST unless
    the column says otherwise."""

    kind: str
    title: str
    period: ReportPeriod | None  # None: a snapshot of now (open deals, tasks due)
    columns: list[ReportColumn]
    rows: list[dict[str, Any]]
    totals: dict[str, Any] | None = None
    chart: ReportChart | None = None
    source: Literal["rules", "ai"] = "rules"
    asOf: datetime
    note: str | None = None
    compare: ReportCompare | None = None
    # The question asked for the comparison ("this month vs last month"): the page opens with it on.
    compareOn: bool = False


def now() -> datetime:
    return datetime.now(UTC)


def num(value: Decimal | int | float | None) -> float | int | None:
    """A figure for a report row: whole numbers stay whole, money keeps its paise."""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    return float(Decimal(value).quantize(Decimal("0.01")))


def pct(part: Decimal | int | float, whole: Decimal | int | float) -> float | None:
    return round(float(part) * 100 / float(whole), 1) if whole else None


def change(now_value: Any, before: Any) -> float | None:
    """Whole-period change in percent; None when there was nothing before to compare with."""
    if not isinstance(now_value, (int, float)) or not isinstance(before, (int, float)):
        return None
    return round((now_value - before) * 100 / before, 1) if before else None


def compared(
    period: ReportPeriod,
    columns: list[ReportColumn],
    now_rows: list[dict[str, Any]],
    before_rows: list[dict[str, Any]],
    keys: list[str],
    now_totals: dict[str, Any] | None = None,
    before_totals: dict[str, Any] | None = None,
) -> ReportCompare:
    """The period before, as extra columns: each measure in `keys` before, and the change in %."""
    label = {c.key: c for c in columns}
    extra: list[ReportColumn] = []
    for key in keys:
        col = label[key]
        extra.append(ReportColumn(key=f"prev_{key}", label=f"{col.label}, before", type=col.type))
        extra.append(ReportColumn(key=f"chg_{key}", label=f"{col.label}, change", type="percent"))
    by_key = {str(r.get("_key")): r for r in before_rows}
    rows = []
    for row in now_rows:
        was = by_key.get(str(row.get("_key")), {})
        out: dict[str, Any] = {"_key": row.get("_key")}
        for key in keys:
            before = was.get(key, 0 if isinstance(row.get(key), (int, float)) else None)
            out[f"prev_{key}"] = before
            out[f"chg_{key}"] = change(row.get(key), before)
        rows.append(out)
    totals = None
    if now_totals is not None and before_totals is not None:
        totals = {}
        for key in keys:
            totals[f"prev_{key}"] = before_totals.get(key)
            totals[f"chg_{key}"] = change(now_totals.get(key), before_totals.get(key))
    return ReportCompare(period=period, columns=extra, rows=rows, totals=totals)


# ── The period asked about ──
PeriodKind = Literal[
    "today",
    "yesterday",
    "this_week",
    "last_week",
    "this_month",
    "last_month",
    "this_quarter",
    "last_quarter",
    "this_fy",
    "last_fy",
    "custom",
]


@dataclass(frozen=True)
class AskedPeriod:
    kind: PeriodKind
    label: str
    start: date
    end: date

    def out(self) -> ReportPeriod:
        return ReportPeriod(label=self.label, start=self.start, end=self.end)


def _fy_label(start: date) -> str:
    return f"FY {start.year}-{str(start.year + 1)[2:]}"


def day_label(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def _month_label(start: date) -> str:
    return f"{MONTHS[start.month - 1]} {start.year}"


def _fy_month(fiscal_year_start: str) -> int:
    try:
        return int(fiscal_year_start.split("-")[0])
    except (ValueError, IndexError):
        return 4


def named(kind: PeriodKind, today: date, fiscal_year_start: str = "04-01") -> AskedPeriod:
    """A named period, to today where it is still running."""
    fm = _fy_month(fiscal_year_start)
    monday = today - timedelta(days=today.weekday())
    if kind == "today":
        return AskedPeriod(kind, "today", today, today)
    if kind == "yesterday":
        y = today - timedelta(days=1)
        return AskedPeriod(kind, "yesterday", y, y)
    if kind == "this_week":
        return AskedPeriod(kind, "this week", monday, today)
    if kind == "last_week":
        return AskedPeriod(kind, "last week", monday - timedelta(days=7), monday - timedelta(1))
    if kind == "last_month":
        end = cal.month_start(today) - timedelta(days=1)
        return AskedPeriod(kind, "last month", cal.month_start(end), end)
    if kind == "this_quarter":
        start = cal.quarter_start(today, fm)
        return AskedPeriod(kind, "this quarter", start, today)
    if kind == "last_quarter":
        end = cal.quarter_start(today, fm) - timedelta(days=1)
        return AskedPeriod(kind, "last quarter", cal.quarter_start(end, fm), end)
    if kind == "this_fy":
        start = cal.fy_start_date(today, fm)
        return AskedPeriod(kind, f"this financial year ({_fy_label(start)})", start, today)
    if kind == "last_fy":
        start = cal.fy_start_date(cal.fy_start_date(today, fm) - timedelta(days=1), fm)
        return AskedPeriod(
            kind, f"last financial year ({_fy_label(start)})", start, cal.fy_end_date(start)
        )
    return AskedPeriod("this_month", "this month", cal.month_start(today), today)


def _q(text: str) -> str:
    return " ".join(text.casefold().replace("’", "'").split())


_MONTH_WORD = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
_DAY = (
    r"(\d{4}-\d{1,2}-\d{1,2}"  # 2026-10-01
    r"|\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?"  # 1/10 or 01/10/2026 (day first, as in India)
    r"|\d{1,2}(?:st|nd|rd|th)?\s+" + _MONTH_WORD + r"(?:,?\s+\d{4})?"  # 1 Oct 2026
    r"|" + _MONTH_WORD + r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?)"  # Oct 1, 2026
)
RANGE = re.compile(r"\b(?:from|between)?\s*" + _DAY + r"\s+(?:to|till|until|and|-|–)\s+" + _DAY)


def _month_no(word: str) -> int:
    return [m[:3] for m in FULL_MONTHS].index(word[:3]) + 1


def read_day(text: str, today: date) -> date | None:
    """A day as people write it in India: 2026-10-01, 1/10/2026, 1 Oct (2026), Oct 1."""
    t = text.strip().casefold()
    try:
        if m := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", t):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?", t):
            year = int(m[3]) if m[3] else today.year
            year = year + 2000 if year < 100 else year
            return date(year, int(m[2]), int(m[1]))
        if m := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+),?(?:\s+(\d{4}))?", t):
            return date(int(m[3]) if m[3] else today.year, _month_no(m[2]), int(m[1]))
        if m := re.fullmatch(r"([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?(?:\s+(\d{4}))?", t):
            return date(int(m[3]) if m[3] else today.year, _month_no(m[1]), int(m[2]))
    except ValueError:
        return None
    return None


def period_in(question: str, today: date, fiscal_year_start: str = "04-01") -> AskedPeriod | None:
    """The period named in the question, or None when it names none."""
    q = _q(question)
    if m := RANGE.search(q):
        start, end = read_day(m.group(1), today), read_day(m.group(2), today)
        if start and end and start <= end:
            label = f"{day_label(start)} to {day_label(end)}"
            return AskedPeriod("custom", label, start, end)
    checks: list[tuple[PeriodKind, str]] = [
        ("yesterday", r"\b(yesterday|kal ke)\b"),
        ("today", r"\b(today|aaj)\b"),
        ("last_week", r"\b(last|previous|pichh?le) (week|hafte)\b"),
        ("this_week", r"\b(this|is) (week|hafte|hafta)\b|\bweek'?s\b"),
        ("last_month", r"\b(last|previous|pichh?le) (month|mahine)\b"),
        ("this_month", r"\b(this|is) (month|mahine)\b|\bmonth to date\b|\bmtd\b"),
        ("last_quarter", r"\b(last|previous|pichh?le) (quarter|qtr)\b"),
        ("this_quarter", r"\b(this|is) (quarter|qtr)\b|\bquarter to date\b|\bqtd\b"),
        ("last_fy", r"\b(last|previous|pichh?le) (financial|fiscal) year\b|\blast fy\b"),
        (
            "this_fy",
            r"\b(this|is|current) (financial|fiscal) year\b|\bthis fy\b|\bytd\b|\bfy\b"
            r"|\byear to date\b",
        ),
    ]
    # The first named in the question leads ("this month vs last month": this month).
    found = [(m.start(), kind) for kind, pattern in checks if (m := re.search(pattern, q))]
    if not found:
        return None
    return named(min(found)[1], today, fiscal_year_start)


def before(p: AskedPeriod, today: date, fiscal_year_start: str = "04-01") -> AskedPeriod:
    """The period to compare with: the one before, over the same days when this one is still
    running (1 to 30 Nov against 1 to 30 Oct); a range, the same number of days just before."""
    fm = _fy_month(fiscal_year_start)
    if p.kind in ("today", "yesterday"):
        d = p.start - timedelta(days=1)
        return AskedPeriod("custom", "the day before", d, d)
    if p.kind == "custom":
        days = (p.end - p.start).days + 1
        end = p.start - timedelta(days=1)
        start = end - timedelta(days=days - 1)
        return AskedPeriod("custom", f"{day_label(start)} to {day_label(end)}", start, end)
    if p.kind in ("this_week", "last_week"):
        start = p.start - timedelta(days=7)
        natural_end = p.start - timedelta(days=1)
        word = "last week" if p.kind == "this_week" else "the week before"
    elif p.kind in ("this_month", "last_month"):
        natural_end = p.start - timedelta(days=1)
        start = cal.month_start(natural_end)
        word = _month_label(start)
    elif p.kind in ("this_quarter", "last_quarter"):
        natural_end = p.start - timedelta(days=1)
        start = cal.quarter_start(natural_end, fm)
        word = "last quarter" if p.kind == "this_quarter" else "the quarter before"
    else:  # financial years
        natural_end = p.start - timedelta(days=1)
        start = cal.fy_start_date(natural_end, fm)
        word = _fy_label(start)
    running = p.end == today and p.kind.startswith("this_")
    if not running:
        return AskedPeriod("custom", word, start, natural_end)
    elapsed = (p.end - p.start).days
    end = min(start + timedelta(days=elapsed), natural_end)
    return AskedPeriod(
        "custom", f"{word}, same days ({day_label(start)} to {day_label(end)})", start, end
    )


COMPARE_WORDS = re.compile(
    r"\b(compare\w*|comparison|vs\.?|versus|against last|than last|mukabl\w*|tulna)\b"
)


def wants_compare(question: str) -> bool:
    return bool(COMPARE_WORDS.search(_q(question)))


# What a person says to act on the report already shown: no new report, no model call.
EXPORT_WORDS = re.compile(
    r"\b(export|download|csv|excel|xlsx|xls|spreadsheet|sheet)\b|\bas (a )?(csv|file)\b"
)
CHART_WORDS = re.compile(r"\b(chart|graph|plot|visuali[sz]e)\b")
COPY_WORDS = re.compile(r"\bcopy\b")
EXCEL_WORDS = re.compile(r"\b(excel|xlsx|xls|spreadsheet)\b")
ReportAction = Literal["csv", "excel", "chart", "copy"]


def action_in(question: str) -> ReportAction | None:
    """What to do with a report: download it, draw it or copy it; None when not asked."""
    q = _q(question)
    if EXCEL_WORDS.search(q):
        return "excel"
    if EXPORT_WORDS.search(q):
        return "csv"
    if CHART_WORDS.search(q):
        return "chart"
    if COPY_WORDS.search(q) and re.search(r"\b(table|report|this|it)\b", q):
        return "copy"
    return None


ACTION_TEXT: dict[str, str] = {
    "csv": "Here is “{title}” again. It is downloading as a CSV file; the buttons under it"
    " download or copy it again.",
    "excel": "Janus can't make .xlsx files yet, so “{title}” is downloading as a CSV file,"
    " which opens in Excel.",
    "chart": "Here is “{title}” as a chart.",
    "copy": "Here is “{title}” again. Use Copy table under it to copy it.",
}
NO_CHART_TEXT = "“{title}” has no chart: it is a list, not figures to draw. Here is the table."
NO_REPORT_TEXT = (
    "There is no report in this chat yet to export or draw. Ask for one first, such as"
    " “pipeline by stage”, “sales by rep this month” or “leads by source last week”, then say"
    " “export this” or “make a chart”."
)


def acted(report: Report, action: ReportAction) -> str:
    if action == "chart" and report.chart is None:
        return NO_CHART_TEXT.format(title=report.title)
    return ACTION_TEXT[action].format(title=report.title)


def last_report(turns: list[dict[str, Any]]) -> Report | None:
    """The newest report kept in a chat's turns (oldest first, as chats.history gives them)."""
    for turn in reversed(turns):
        raw = (turn.get("meta") or {}).get("report")
        if isinstance(raw, dict):
            try:
                return Report.model_validate(raw)
            except ValueError:
                continue
    return None
