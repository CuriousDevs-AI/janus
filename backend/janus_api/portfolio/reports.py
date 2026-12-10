"""Reports in the Business chat (Janus Intelligence for one company, or across the Portfolio).

The money reports (top customers by sales, invoiced, collected and owed by month) need the
person's money role (portfolio:finance) in each company; sales by workspace (or by company across
the Portfolio) and the CRM reports (pipeline by stage, sales by person, leads by source, losses)
need only portfolio:read, as the Business summary does. Each company is read on its own, under its
own context, and the session's context is put back after. Every figure is worked out here, by the
same functions the Portfolio's own cards use; a model only writes the sentence above it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.business import service as business_service
from janus_api.core import calendar as cal
from janus_api.core import reports as rp
from janus_api.core.reports import AskedPeriod, Report, ReportChart, ReportColumn
from janus_api.core.tenancy import set_context
from janus_api.crm import overview as crm
from janus_api.finance import overview as finance
from janus_api.org import overview as org
from janus_api.org import service as org_service
from janus_api.portfolio.access import readable_companies
from janus_api.portfolio.periods import inr, today_ist
from janus_api.portfolio.trends import month_spans

Col = ReportColumn

TOP_CUSTOMERS = re.compile(
    r"\b(top|biggest|best|largest|leading|highest|sabse bad\w*)\b(\s+\d+)?\s+"
    r"(customers?|clients?|buyers?|grahak)\b"
    r"|\b(customers?|clients?)\b.*\bby (revenue|value|sales|billing)\b"
)
MONEY_WORDS = r"collect\w*|collection|owed?|owing|receivables?|outstanding|invoiced?|billing|sales"
BY_MONTH = re.compile(
    r"\b(by|per|each|every|har)\s+month\b|\bmonth[\s-]?(wise|ly|on month)\b|\bmahine[\s-]?wise\b"
    r"|\btrend\b|\bover time\b"
)
COLLECTED_VS_OWED = re.compile(
    r"\bcollect\w*\b.*\b(owed?|owing|outstanding|receivables?|due|pending)\b"
    r"|\b(owed?|owing|outstanding|receivables?)\b.*\bcollect\w*\b"
)
BY_WORKSPACE = re.compile(
    r"\b(by|per|each|across|every)\s+(workspaces?|compan(y|ies)|business(es)?|pipelines?|units?)\b"
    r"|\b(workspace|company|business)[\s-]?wise\b"
)
TOP_N = re.compile(r"\btop\s+(\d{1,2})\b")
# A company's money loss ("which company made a loss", "are we in the red"), not deals lost: the
# profit answer on the page, not the CRM's losses by reason.
MONEY_LOSS = re.compile(
    r"\b(made|make|makes|making|run(s|ning)?|post(ed)?|book(ed)?)\s+an?\s+loss\b"
    r"|\bloss[\s-]?making\b|\blosing money\b|\bin the red\b|\bprofit (and|or|&) loss\b"
)
# Profit, margin or loss as the measure ("compare profit across companies", "margin by
# company"): the page's profit answer, never a table of sales by company.
PROFIT = re.compile(
    r"\bprofit\w*|\bmargins?\b|\bloss(es)?\b|\blosing\b|\bin the red\b|\blost money\b"
)
CRM_INTENTS = ("stages", "reps", "sources", "leads_in", "losses")


def _q(text: str) -> str:
    return " ".join(text.casefold().replace("’", "'").split())


def kind_of(question: str) -> str | None:
    """Which Business report the question asks for, or None."""
    q = _q(question)
    if TOP_CUSTOMERS.search(q):
        return "top_customers"
    if COLLECTED_VS_OWED.search(q) or (BY_MONTH.search(q) and re.search(rf"\b({MONEY_WORDS})", q)):
        return "collections_by_month"
    if BY_WORKSPACE.search(q):
        return None if PROFIT.search(q) else "sales_by_workspace"
    if MONEY_LOSS.search(q):
        return None
    intent = crm.question_intent(question)
    return intent if intent in CRM_INTENTS else None


@dataclass(frozen=True)
class Company:
    tenant_id: int
    name: str
    money: bool
    # Deal value hidden by the person's CRM role there (field-level security): deals are counted,
    # not valued.
    deal_value_hidden: bool = False


async def _companies(db: AsyncSession, user_id: int, company_id: str | None) -> list[Company]:
    """The companies asked about that this person's Portfolio shows, with whether their role
    there includes money."""
    out = []
    for tenant_id in await readable_companies(db, user_id):
        if company_id is not None and str(tenant_id) != company_id:
            continue
        await set_context(db, user_id=user_id, tenant_id=tenant_id)
        _, role = await org_service.membership(db, user_id, tenant_id)
        company = await org.company(db, tenant_id)
        if company is None or "portfolio:read" not in role.permissions:
            continue
        hidden = await business_service.deal_value_hidden(db, tenant_id, user_id)
        out.append(
            Company(tenant_id, company.name, "portfolio:finance" in role.permissions, hidden)
        )
    return out


HIDDEN = "Hidden for your role"
HIDDEN_NOTE = "Deal value is hidden for your role, so deals are counted, not valued."
# The money columns each report takes from the books, which Deal value does not hide; every other
# money column (the CRM's reports, won and open value) is deal value.
BOOKS = {
    "top_customers": frozenset({"sales"}),
    "collections_by_month": frozenset({"invoiced", "collected", "owed"}),
    "sales_by_company": frozenset({"invoiced"}),
    "sales_by_workspace": frozenset({"invoiced"}),
}


def without_deal_value(report: Report, keep: frozenset[str] = frozenset()) -> Report:
    """The report without its deal-value columns (every money column but those in `keep`, which
    come from the books), for a person whose CRM role hides deal value. Counts stay."""
    drop = {c.key for c in report.columns if c.type == "money" and c.key not in keep}
    if not drop:
        return report
    gone = drop | {f"prev_{k}" for k in drop} | {f"chg_{k}" for k in drop}

    def rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{k: v for k, v in row.items() if k not in gone} for row in items]

    def totals(items: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if items is None else {k: v for k, v in items.items() if k not in gone}

    columns = [c for c in report.columns if c.key not in drop]
    chart = report.chart
    if chart is not None and chart.y in drop:
        counts = [c.key for c in columns if c.type == "number"]
        chart = chart.model_copy(update={"y": counts[0], "series": None}) if counts else None
    elif chart is not None and chart.series:
        chart = chart.model_copy(update={"series": [s for s in chart.series if s not in drop]})
    compare = report.compare
    if compare is not None:
        compare = compare.model_copy(
            update={
                "columns": [c for c in compare.columns if c.key not in gone],
                "rows": rows(compare.rows),
                "totals": totals(compare.totals),
            }
        )
    note = f"{report.note} {HIDDEN_NOTE}" if report.note else HIDDEN_NOTE
    return report.model_copy(
        update={
            "columns": columns,
            "rows": rows(report.rows),
            "totals": totals(report.totals),
            "chart": chart,
            "compare": compare,
            "note": note,
        }
    )


def kept_without_deal_value(report: dict[str, Any]) -> dict[str, Any] | None:
    """A report kept in a saved chat as it reads live for someone whose CRM role hides deal value:
    without its deal-value columns, the books' (`BOOKS`) kept. None when it is not a report."""
    try:
        found = Report.model_validate(report)
    except ValidationError:
        return None
    kept = without_deal_value(found, BOOKS.get(found.kind, frozenset()))
    return kept.model_dump(mode="json")


def default_period(key: str, today: date) -> AskedPeriod:
    """The page's period: this month, quarter or financial year to date, or the last 7 days."""
    if key == "week":
        return AskedPeriod("custom", "the last 7 days", today - timedelta(days=6), today)
    kind: rp.PeriodKind = {"quarter": "this_quarter", "fy": "this_fy"}.get(key, "this_month")  # type: ignore[assignment]
    return rp.named(kind, today)


def _rupees(paise: int) -> float:
    return float(Decimal(paise) / 100)


def _sum(rows: list[dict[str, Any]], key: str) -> Any:
    values = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
    total = sum(values) if values else 0
    return round(total, 2) if isinstance(total, float) else total


NO_MONEY = (
    "Customer sales and collections need a role that includes money in this company, and yours"
    " does not. Ask the Owner if you need them."
)


# ── Top customers by sales ──
async def _top_customers(
    db: AsyncSession, user_id: int, companies: list[Company], p: AskedPeriod, question: str
) -> tuple[str, Report | None]:
    money = [c for c in companies if c.money]
    if not money:
        return NO_MONEY, None
    found = TOP_N.search(_q(question))
    limit = min(max(int(found.group(1)), 1), 20) if found else 5
    b = rp.before(p, today_ist())
    now_rows: list[dict[str, Any]] = []
    then: dict[str, int] = {}
    for c in money:
        await set_context(db, user_id=user_id, tenant_id=c.tenant_id)
        sold = await finance.sales_by_customer(db, c.tenant_id, p.start, p.end)
        before = await finance.sales_by_customer(db, c.tenant_id, b.start, b.end)
        for name, paise in sold.items():
            if paise:
                now_rows.append(
                    {
                        "_key": f"{c.tenant_id}:{name}",
                        "customer": name,
                        "company": c.name,
                        "sales": _rupees(paise),
                    }
                )
        then.update({f"{c.tenant_id}:{name}": paise for name, paise in before.items()})
    total = sum(r["sales"] for r in now_rows)
    now_rows.sort(key=lambda r: (-r["sales"], r["customer"]))
    rows = now_rows[:limit]
    for r in rows:
        r["share"] = rp.pct(r["sales"], total)
    columns = [Col(key="customer", label="Customer")]
    if len(money) > 1:
        columns.append(Col(key="company", label="Company"))
    columns += [
        Col(key="sales", label="Sales before GST", type="money"),
        Col(key="share", label="Share of sales", type="percent"),
    ]
    before_rows = [{"_key": r["_key"], "sales": _rupees(then.get(r["_key"], 0))} for r in rows]
    report = Report(
        kind="top_customers",
        title=f"Top {len(rows)} customers by sales, {p.label}"
        if rows
        else f"Top customers, {p.label}",
        period=p.out(),
        columns=columns,
        rows=rows,
        totals={
            "customer": "Total shown",
            "sales": _sum(rows, "sales"),
            "share": rp.pct(_sum(rows, "sales"), total),
        }
        if rows
        else None,
        chart=ReportChart(type="bar", x="customer", y="sales"),
        asOf=rp.now(),
        note="Invoiced before GST, less nothing for credit notes; opening balances are left out.",
        compare=rp.compared(b.out(), columns, rows, before_rows, ["sales"]),
        compareOn=rp.wants_compare(question),
    )
    if not rows:
        return f"No invoice was raised {p.label}, so there are no top customers yet.", report
    first = rows[0]
    text = (
        f"Your top {len(rows)} {'customer' if len(rows) == 1 else 'customers'} {p.label}, by sales"
        f" before GST: {first['customer']} leads with {inr(Decimal(str(first['sales'])))}"
        f" ({first['share']}% of all sales)."
    )
    return text, report


# ── Invoiced, collected and owed by month ──
async def _collections(
    db: AsyncSession, user_id: int, companies: list[Company], asked: AskedPeriod | None
) -> tuple[str, Report | None]:
    money = [c for c in companies if c.money]
    if not money:
        return NO_MONEY, None
    today = today_ist()
    if asked is not None and (asked.end - asked.start).days > 40:
        spans: list[tuple[date, date]] = []
        day = asked.start
        while day <= asked.end:
            spans.append((day, min(cal.month_end(day), asked.end)))
            day = cal.month_end(day) + timedelta(days=1)
        label = asked.label
        period = asked.out()
    else:
        spans = month_spans(today, 6)
        label = "the last 6 months"
        period = rp.ReportPeriod(label=label, start=spans[0][0], end=spans[-1][1])
    rows = []
    for start, end in spans:
        invoiced = collected = owed = 0
        for c in money:
            await set_context(db, user_id=user_id, tenant_id=c.tenant_id)
            flow = await finance.flow(db, c.tenant_id, start, end)
            invoiced += flow.invoiced
            collected += flow.collected
            owed += await finance.receivable_on(db, c.tenant_id, min(end, today))
        rows.append(
            {
                "_key": f"{start:%Y-%m}",
                "month": f"{rp.MONTHS[start.month - 1]} {start.year}",
                "invoiced": _rupees(invoiced),
                "collected": _rupees(collected),
                "owed": _rupees(owed),
            }
        )
    last = rows[-1]
    report = Report(
        kind="collections_by_month",
        title=f"Invoiced, collected and owed by month, {label}",
        period=period,
        columns=[
            Col(key="month", label="Month"),
            Col(key="invoiced", label="Invoiced", type="money"),
            Col(key="collected", label="Collected", type="money"),
            Col(key="owed", label="Owed at month end", type="money"),
        ],
        rows=rows,
        totals={
            "month": "Total",
            "invoiced": _sum(rows, "invoiced"),
            "collected": _sum(rows, "collected"),
            "owed": last["owed"],
        },
        chart=ReportChart(
            type="line", x="month", y="collected", series=["invoiced", "collected", "owed"]
        ),
        asOf=rp.now(),
        note="Amounts include GST, as invoices and payments do. Owed is what customers still"
        " owed at the end of each month (today, for this month)"
        + (f", across {len(money)} companies." if len(money) > 1 else "."),
    )
    text = (
        f"{label[0].upper() + label[1:]}: {inr(Decimal(str(_sum(rows, 'collected'))))} collected"
        f" against {inr(Decimal(str(_sum(rows, 'invoiced'))))} invoiced. Customers owed"
        f" {inr(Decimal(str(last['owed'])))} at the end of {last['month']}"
        + (" (today)." if spans[-1][1] == today else ".")
    )
    return text, report


# ── Sales by workspace (one company) or by company (the Portfolio) ──
async def _sales_by_unit(
    db: AsyncSession, user_id: int, companies: list[Company], p: AskedPeriod, question: str
) -> tuple[str, Report | None]:
    b = rp.before(p, today_ist())
    rows: list[dict[str, Any]] = []
    before_rows: list[dict[str, Any]] = []
    by_company = len(companies) > 1
    money = by_company and any(c.money for c in companies)

    async def line(
        key: str, name: str, tenant_id: int, crm_id: int | None, hidden: bool = False
    ) -> None:
        # A company whose deal value the person's role hides: its deals counted, not valued.
        now = await crm.activity(db, tenant_id, p.start, p.end, crm_id)
        was = await crm.activity(db, tenant_id, b.start, b.end, crm_id)
        pipe = await crm.pipeline(db, tenant_id, crm_id)
        rows.append(
            {
                "_key": key,
                "unit": name,
                "leads": now.leads,
                "won": now.won_deals,
                "won_value": None if hidden else rp.num(now.won_value),
                "open_value": None if hidden else rp.num(pipe.pipeline_value),
            }
        )
        before_rows.append(
            {
                "_key": key,
                "leads": was.leads,
                "won": was.won_deals,
                "won_value": None if hidden else rp.num(was.won_value),
            }
        )

    for c in companies:
        await set_context(db, user_id=user_id, tenant_id=c.tenant_id)
        if by_company:
            await line(str(c.tenant_id), c.name, c.tenant_id, None, c.deal_value_hidden)
            if money:
                flow = await finance.flow(db, c.tenant_id, p.start, p.end) if c.money else None
                rows[-1]["invoiced"] = _rupees(flow.invoiced) if flow else None
            continue
        spaces = await crm.workspaces(db, c.tenant_id)
        for crm_id, name in spaces:
            await line(f"w{crm_id}", name, c.tenant_id, crm_id, c.deal_value_hidden)
        # Records in no workspace (older ones): the company's figures less the workspaces'.
        whole = await crm.activity(db, c.tenant_id, p.start, p.end, None)
        rest = whole.won_value - sum((Decimal(str(r["won_value"] or 0)) for r in rows), Decimal(0))
        rest_leads = whole.leads - sum(r["leads"] for r in rows)
        rest_won = whole.won_deals - sum(r["won"] for r in rows)
        if spaces and (rest > 0 or rest_leads > 0 or rest_won > 0):
            rows.append(
                {
                    "_key": "none",
                    "unit": "Not in a workspace",
                    "leads": rest_leads,
                    "won": rest_won,
                    "won_value": None if c.deal_value_hidden else rp.num(rest),
                    "open_value": None,
                }
            )
    unit = "Company" if by_company else "Workspace"
    columns = [
        Col(key="unit", label=unit),
        Col(key="leads", label="New leads", type="number"),
        Col(key="won", label="Deals won", type="number"),
        Col(key="won_value", label="Won value", type="money"),
        Col(key="open_value", label="Open now", type="money"),
    ]
    if money:
        columns.append(Col(key="invoiced", label="Invoiced", type="money"))
    keys = ["leads", "won", "won_value"]
    totals = {"unit": "Total", **{k: _sum(rows, k) for k in [*keys, "open_value"]}}
    hidden = [c for c in companies if c.deal_value_hidden]
    if hidden:
        # A total of only the companies shown would read as the group's: no money total.
        totals["won_value"] = totals["open_value"] = None
    if money:
        totals["invoiced"] = _sum(rows, "invoiced")
    report = Report(
        kind="sales_by_company" if by_company else "sales_by_workspace",
        title=f"Sales by {unit.lower()}, {p.label}",
        period=p.out(),
        columns=columns,
        rows=rows,
        totals=totals if len(rows) > 1 else None,
        chart=ReportChart(type="bar", x="unit", y="won_value"),
        asOf=rp.now(),
        note="Won value is before GST; open now is today's open pipeline."
        + (" Invoiced includes GST." if money else ""),
        compare=rp.compared(
            b.out(),
            columns,
            rows,
            before_rows,
            ["won_value", "leads"],
            totals,
            {k: _sum(before_rows, k) for k in keys},
        ),
        compareOn=rp.wants_compare(question),
    )
    if not rows:
        return "There is no CRM workspace with figures yet.", report
    if len(hidden) == len(companies):
        report = without_deal_value(report, BOOKS[report.kind])
        won = sum(r["won"] for r in rows)
        return (
            f"Sales by {unit.lower()}, {p.label}: {won} {'deal' if won == 1 else 'deals'} won."
            f" {HIDDEN_NOTE}",
            report,
        )
    if hidden:
        report = report.model_copy(
            update={
                "note": f"{report.note} Deal value is hidden for your role in"
                f" {', '.join(c.name for c in hidden)}: deals there are counted, not valued."
            }
        )
    best = max(rows, key=lambda r: r["won_value"] or 0)
    text = (
        f"Sales by {unit.lower()}, {p.label}: {best['unit']} won the most,"
        f" {inr(Decimal(str(best['won_value'] or 0)))} from {best['won']}"
        f" {'deal' if best['won'] == 1 else 'deals'}."
        if best["won_value"]
        else f"Sales by {unit.lower()}, {p.label}: nothing was won yet."
    )
    return text, report


# ── The CRM's reports, for the whole company ──
async def _crm(
    db: AsyncSession, company: Company, intent: str, p: AskedPeriod, question: str
) -> tuple[str, Report | None]:
    report = await crm.company_report(db, company.tenant_id, intent, p, question)
    if company.deal_value_hidden:
        # Every money figure in the CRM's reports is deal value: dropped, counts stay.
        report = without_deal_value(report)
    total = report.totals or {}
    if intent == "stages" and company.deal_value_hidden:
        return (
            f"{company.name} has {total.get('deals', 0)} open deals, by stage. {HIDDEN_NOTE}",
            report,
        )
    if intent == "stages":
        text = (
            f"{company.name} has {inr(Decimal(str(total.get('value') or 0)))} open in"
            f" {total.get('deals', 0)} deals, by stage."
        )
        return text, report
    if intent == "reps":
        return f"Sales by person at {company.name}, {p.label}.", report
    if intent in ("sources", "leads_in"):
        return (
            f"{total.get('leads', 0)} leads came in {p.label} at {company.name}, by source.",
            report,
        )
    return f"Losses by reason at {company.name}, {p.label}.", report


async def report_for(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    question: str,
    period_key: str = "month",
    company_id: str | None = None,
) -> tuple[str | None, Report | None]:
    """(the sentence, the report) for a question that asks for a Business report; (None, None)
    when it asks for none. Raises nothing for a company outside the person's Portfolio: it is left
    out, as every Portfolio read does."""
    kind = kind_of(question)
    if kind is None:
        return None, None
    today = today_ist()
    asked = rp.period_in(question, today)
    p = asked or default_period(period_key, today)
    try:
        companies = await _companies(db, user_id, company_id)
        if not companies:
            return None, None
        if kind == "top_customers":
            return await _top_customers(db, user_id, companies, p, question)
        if kind == "collections_by_month":
            return await _collections(db, user_id, companies, asked)
        if kind == "sales_by_workspace":
            return await _sales_by_unit(db, user_id, companies, p, question)
        if len(companies) == 1:
            await set_context(db, user_id=user_id, tenant_id=companies[0].tenant_id)
            return await _crm(db, companies[0], kind, p, question)
        return None, None
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)


def as_fact(report: Report) -> str:
    """The report as one line a model can quote: its title and each row's figures."""
    labels = {c.key: c.label for c in report.columns}
    rows = [
        ", ".join(
            f"{labels[k]} {v}"
            for k, v in row.items()
            if not k.startswith("_") and k in labels and v not in (None, "")
        )
        for row in report.rows[:15]
    ]
    return f"Report “{report.title}” (rupees): " + "; ".join(rows)
