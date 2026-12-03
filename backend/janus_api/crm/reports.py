"""Reports under Janus Intelligence's CRM answers: pipeline by stage, sales by person, leads and
conversion by source, top customers, follow-ups by person, won against target, losses by reason
and figures by month.

Each is worked out by the same engine as Sales Analytics (crm/analytics), in the asker's scope
(`Ctx`), so a report and the matching Sales Analytics card always agree. Where a period is asked,
the report also carries the period before (core/reports.before), for "Compare with last period".
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core import calendar as cal
from janus_api.core import reports as rp
from janus_api.core.reports import AskedPeriod, Report, ReportChart, ReportColumn
from janus_api.crm import analytics as engine
from janus_api.crm.models import Contact, Deal, Lead

Col = ReportColumn


def at(c: engine.Ctx, p: AskedPeriod) -> engine.Ctx:
    return c.at(replace(c.f, start=p.start, end=p.end))


def period_or_month(c: engine.Ctx, p: AskedPeriod | None) -> AskedPeriod:
    return p or rp.named("this_month", c.today, c.clock.fiscal_year_start)


def _before(c: engine.Ctx, p: AskedPeriod) -> AskedPeriod:
    return rp.before(p, c.today, c.clock.fiscal_year_start)


def _title(what: str, p: AskedPeriod | None) -> str:
    return f"{what}, {p.label}" if p else what


def _source_label(key: str) -> str:
    from janus_api.crm.assistant import source_label

    return source_label(key)


# ── Pipeline by stage (open now) ──
async def pipeline_by_stage(
    c: engine.Ctx, lines: list[engine.StageLine], slipped: int, undated: int
) -> Report:
    rows = [
        {
            "_key": line.stage,
            "_href": "/deals",
            "stage": line.label,
            "deals": line.deals,
            "value": rp.num(line.value),
            "weighted": rp.num(line.weighted),
        }
        for line in lines
    ]
    notes = []
    if slipped:
        notes.append(f"{slipped} past the expected close date")
    if undated:
        notes.append(f"{undated} with no close date")
    return Report(
        kind="pipeline_by_stage",
        title="Open pipeline by stage",
        period=None,
        columns=[
            Col(key="stage", label="Stage"),
            Col(key="deals", label="Deals", type="number"),
            Col(key="value", label="Value", type="money"),
            Col(key="weighted", label="Weighted", type="money"),
        ],
        rows=rows,
        totals={
            "stage": "Total",
            "deals": sum(line.deals for line in lines),
            "value": rp.num(sum((line.value for line in lines), Decimal(0))),
            "weighted": rp.num(sum((line.weighted for line in lines), Decimal(0))),
        },
        chart=ReportChart(type="bar", x="stage", y="value"),
        asOf=rp.now(),
        note="Deals open now, whatever the period. " + (", ".join(notes) + "." if notes else ""),
    )


# ── Sales by person ──
def _rep_rows(lines: list[engine.RepLine]) -> list[dict[str, Any]]:
    return [
        {
            "_key": str(line.owner_id) if line.owner_id is not None else "none",
            "name": line.name,
            "leads": line.leads,
            "won": line.won,
            "won_value": rp.num(line.won_value),
            "open_value": rp.num(line.open_value),
            "target": rp.num(line.target) if line.target else None,
            "attainment": rp.pct(line.won_value, line.target) if line.target else None,
        }
        for line in lines
        if line.leads or line.won or line.open_value or line.open_leads or line.owner_id
    ]


REP_COLUMNS = [
    Col(key="name", label="Person"),
    Col(key="leads", label="New leads", type="number"),
    Col(key="won", label="Deals won", type="number"),
    Col(key="won_value", label="Won value", type="money"),
    Col(key="open_value", label="Open now", type="money"),
    Col(key="target", label="Target", type="money"),
    Col(key="attainment", label="Of target", type="percent"),
]


def _sum(rows: list[dict[str, Any]], key: str) -> Any:
    values = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
    total = sum(values) if values else 0
    return round(total, 2) if isinstance(total, float) else total


async def sales_by_rep(
    db: AsyncSession,
    c: engine.Ctx,
    p: AskedPeriod | None,
    lines: list[engine.RepLine],
    *,
    compare_on: bool = False,
) -> Report:
    p = period_or_month(c, p)
    rows = _rep_rows(lines)
    keys = ["leads", "won", "won_value", "open_value"]
    totals: dict[str, Any] = {"name": "Total", **{k: _sum(rows, k) for k in keys}}
    b = _before(c, p)
    before_rows = _rep_rows(await engine.reps(db, at(c, b)))
    before_totals = {k: _sum(before_rows, k) for k in keys}
    own = c.scope.owners is not None and len(c.scope.owners) <= 1
    return Report(
        kind="sales_by_rep",
        title=_title("Sales by person", p),
        period=p.out(),
        columns=REP_COLUMNS,
        rows=rows,
        totals=totals if len(rows) > 1 else None,
        chart=ReportChart(type="bar", x="name", y="won_value"),
        asOf=rp.now(),
        note=("Only your own figures: your role shows no one else's. " if own else "")
        + "Open now is today's open pipeline; targets are monthly.",
        compare=rp.compared(
            b.out(),
            REP_COLUMNS,
            rows,
            before_rows,
            ["won_value", "won", "leads"],
            totals,
            before_totals,
        ),
        compareOn=compare_on,
    )


# ── Leads and conversion by source ──
SOURCE_COLUMNS = [
    Col(key="source", label="Source"),
    Col(key="leads", label="Leads", type="number"),
    Col(key="won", label="Won", type="number"),
    Col(key="conversion", label="Conversion", type="percent"),
    Col(key="won_value", label="Won value", type="money"),
]


def _source_rows(lines: list[engine.SourceLine]) -> list[dict[str, Any]]:
    return [
        {
            "_key": line.source,
            "_href": "/leads",
            "source": _source_label(line.source),
            "leads": line.leads,
            "won": line.won,
            "conversion": engine.pct(line.won, line.leads),
            "won_value": rp.num(line.won_value),
        }
        for line in lines
        if line.leads or line.won
    ]


async def by_source(
    db: AsyncSession,
    c: engine.Ctx,
    p: AskedPeriod | None,
    lines: list[engine.SourceLine],
    *,
    conversion: bool,
    compare_on: bool = False,
) -> Report:
    p = period_or_month(c, p)
    rows = _source_rows(lines)
    leads, won = _sum(rows, "leads"), _sum(rows, "won")
    totals = {
        "source": "Total",
        "leads": leads,
        "won": won,
        "conversion": engine.pct(won, leads),
        "won_value": _sum(rows, "won_value"),
    }
    b = _before(c, p)
    before_rows = _source_rows(await engine.sources(db, at(c, b)))
    bl, bw = _sum(before_rows, "leads"), _sum(before_rows, "won")
    before_totals = {"leads": bl, "won": bw, "conversion": engine.pct(bw, bl)}
    keys = ["conversion", "leads"] if conversion else ["leads", "won"]
    return Report(
        kind="conversion_by_source" if conversion else "leads_by_source",
        title=_title("Conversion by source" if conversion else "Leads by source", p),
        period=p.out(),
        columns=SOURCE_COLUMNS,
        rows=rows,
        totals=totals,
        chart=ReportChart(type="bar", x="source", y="conversion" if conversion else "leads"),
        asOf=rp.now(),
        note="Conversion: leads that came in during the period and were won, out of all that"
        " came in.",
        compare=rp.compared(
            b.out(), SOURCE_COLUMNS, rows, before_rows, keys, totals, before_totals
        ),
        compareOn=compare_on,
    )


# ── Top customers by won value ──
TOP_COLUMNS = [
    Col(key="customer", label="Customer"),
    Col(key="won_value", label="Won value", type="money"),
    Col(key="deals", label="Deals won", type="number"),
    Col(key="share", label="Share of won", type="percent"),
]


async def _won_by_customer(
    db: AsyncSession, c: engine.Ctx, limit: int | None, only: list[int] | None = None
) -> list[tuple[int, Decimal, int]]:
    value = func.sum(engine.credited(c))
    query = (
        select(Lead.contact_id, value, func.count(Deal.id))
        .select_from(engine._deals_from())
        .where(Deal.id.in_(engine.deals_won_ids(c)))
        .group_by(Lead.contact_id)
        .order_by(value.desc(), Lead.contact_id)
    )
    if only is not None:
        query = query.where(Lead.contact_id.in_(only))
    if limit is not None:
        query = query.limit(limit)
    return [(int(i), Decimal(v or 0), int(n)) for i, v, n in (await db.execute(query)).all()]


async def top_customers(
    db: AsyncSession, c: engine.Ctx, p: AskedPeriod | None, limit: int, *, compare_on: bool = False
) -> tuple[Report, list[tuple[int, str, Decimal, int]]]:
    """The report, and (customer id, name, won value, deals) for the answer's list."""
    p = period_or_month(c, p)
    top = await _won_by_customer(db, c, limit)
    ids = [i for i, _, _ in top]
    names = {
        int(i): str(company or name or "A customer")
        for i, name, company in (
            await db.execute(
                select(Contact.id, Contact.name, Contact.company).where(
                    Contact.tenant_id == c.tenant_id, Contact.id.in_(ids)
                )
            )
        ).all()
    }
    total_won = await engine._won_value(db, c, engine.deals_won_ids(c))
    rows = [
        {
            "_key": str(i),
            "_href": f"/customers/{i}",
            "customer": names.get(i, "A customer"),
            "won_value": rp.num(v),
            "deals": n,
            "share": rp.pct(v, total_won),
        }
        for i, v, n in top
    ]
    b = _before(c, p)
    before_rows = [
        {"_key": str(i), "won_value": rp.num(v), "deals": n}
        for i, v, n in await _won_by_customer(db, at(c, b), None, ids)
    ]
    report = Report(
        kind="top_customers",
        title=_title(f"Top {len(rows)} customers by won value" if rows else "Top customers", p),
        period=p.out(),
        columns=TOP_COLUMNS,
        rows=rows,
        totals={
            "customer": "Total shown",
            "won_value": _sum(rows, "won_value"),
            "deals": _sum(rows, "deals"),
            "share": rp.pct(Decimal(str(_sum(rows, "won_value"))), total_won),
        }
        if rows
        else None,
        chart=ReportChart(type="bar", x="customer", y="won_value"),
        asOf=rp.now(),
        note="Won value is before GST; a deal split between people counts each person's share.",
        compare=rp.compared(b.out(), TOP_COLUMNS, rows, before_rows, ["won_value", "deals"]),
        compareOn=compare_on,
    )
    return report, [(i, names.get(i, "A customer"), v, n) for i, v, n in top]


# ── Follow-ups by person (today) ──
async def followups_by_person(
    c: engine.Ctx,
    people: list[int | None],
    late: dict[int | None, int],
    today: dict[int | None, int],
    names: dict[int, str],
) -> Report:
    rows = [
        {
            "_key": str(p) if p is not None else "none",
            "_href": "/activities",
            "person": names.get(p, "A former member") if p is not None else "Nobody",
            "overdue": late.get(p, 0),
            "due_today": today.get(p, 0),
            "total": late.get(p, 0) + today.get(p, 0),
        }
        for p in people
    ]
    return Report(
        kind="followups_by_person",
        title=f"Follow-ups by person, {rp.day_label(c.today)}",
        period=None,
        columns=[
            Col(key="person", label="Person"),
            Col(key="overdue", label="Overdue", type="number"),
            Col(key="due_today", label="Due today", type="number"),
            Col(key="total", label="In all", type="number"),
        ],
        rows=rows,
        totals={
            "person": "Total",
            "overdue": _sum(rows, "overdue"),
            "due_today": _sum(rows, "due_today"),
            "total": _sum(rows, "total"),
        }
        if len(rows) > 1
        else None,
        chart=ReportChart(type="bar", x="person", y="overdue", series=["overdue", "due_today"]),
        asOf=rp.now(),
        note="Open tasks by the person they are assigned to, as of now.",
    )


# ── Won against target (the sales summary) ──
SUMMARY_COLUMNS = [
    Col(key="measure", label="Measure"),
    Col(key="count", label="Count", type="number"),
    Col(key="amount", label="Amount", type="money"),
    Col(key="note", label="Note"),
]


def _summary_rows(s: engine.Summary) -> list[dict[str, Any]]:
    return [
        {"_key": "leads", "measure": "New leads", "count": s.leads_in, "amount": None},
        {
            "_key": "won",
            "measure": "Deals won",
            "count": s.deals_won,
            "amount": rp.num(s.won_value),
        },
        {"_key": "lost", "measure": "Deals lost", "count": s.deals_lost, "amount": None},
    ]


async def summary(
    db: AsyncSession,
    c: engine.Ctx,
    p: AskedPeriod | None,
    s: engine.Summary,
    now: engine.Now,
    target: engine.Target | None,
    *,
    target_asked: bool = False,
    compare_on: bool = False,
) -> Report:
    p = period_or_month(c, p)
    rows = _summary_rows(s)
    for row in rows:
        row["note"] = ""
    rows.append(
        {
            "_key": "open",
            "measure": "Open pipeline",
            "count": now.open_deals,
            "amount": rp.num(now.open_value),
            "note": f"now; weighted {engine.rupees(now.weighted)}",
        }
    )
    if target is not None:
        goal = target.target
        rows.append(
            {
                "_key": "target",
                "measure": "Target this month",
                "count": None,
                "amount": rp.num(goal) if goal else None,
                "note": (f"{rp.pct(target.won, goal)}% won so far" if goal else "No target is set"),
            }
        )
        rows.append(
            {
                "_key": "on_track",
                "measure": "On track for",
                "count": None,
                "amount": rp.num(target.on_track) if target.on_track is not None else None,
                "note": f"by {rp.day_label(target.month_end)}, at this month's pace"
                if target.on_track is not None
                else "too early in the month to project",
            }
        )
    b = _before(c, p)
    before_rows = _summary_rows(await engine.period_summary(db, at(c, b)))
    before_rows += [
        {"_key": k, "count": None, "amount": None} for k in ("open", "target", "on_track")
    ]
    return Report(
        kind="won_vs_target" if target_asked else "sales_summary",
        title=_title("Won against target" if target_asked else "Sales summary", p),
        period=p.out(),
        columns=SUMMARY_COLUMNS,
        rows=rows,
        chart=None,
        asOf=rp.now(),
        note="Won value is before GST. Targets are monthly, so they show for this month only.",
        compare=rp.compared(b.out(), SUMMARY_COLUMNS, rows, before_rows, ["count", "amount"]),
        compareOn=compare_on,
    )


# ── Losses by reason ──
LOSS_COLUMNS = [
    Col(key="reason", label="Reason"),
    Col(key="deals", label="Deals lost", type="number"),
    Col(key="leads", label="Leads dropped", type="number"),
    Col(key="value", label="Deal value lost", type="money"),
]


def _loss_rows(lines: list[engine.LossLine]) -> list[dict[str, Any]]:
    return [
        {
            "_key": line.category,
            "reason": line.label,
            "deals": line.deals,
            "leads": line.leads,
            "value": rp.num(line.value),
        }
        for line in lines
    ]


async def losses(
    db: AsyncSession,
    c: engine.Ctx,
    p: AskedPeriod | None,
    lines: list[engine.LossLine],
    *,
    compare_on: bool = False,
) -> Report:
    p = period_or_month(c, p)
    rows = _loss_rows(lines)
    keys = ["deals", "leads", "value"]
    totals = {"reason": "Total", **{k: _sum(rows, k) for k in keys}}
    b = _before(c, p)
    before_rows = _loss_rows(await engine.losses(db, at(c, b)))
    return Report(
        kind="losses_by_reason",
        title=_title("Losses by reason", p),
        period=p.out(),
        columns=LOSS_COLUMNS,
        rows=rows,
        totals=totals if rows else None,
        chart=ReportChart(type="pie", x="reason", y="deals" if totals["deals"] else "leads"),
        asOf=rp.now(),
        compare=rp.compared(
            b.out(),
            LOSS_COLUMNS,
            rows,
            before_rows,
            ["deals", "value"],
            totals,
            {k: _sum(before_rows, k) for k in keys},
        ),
        compareOn=compare_on,
    )


# ── Figures by month (or week) ──
BY_MONTH = re.compile(
    r"\b(by|per|each|every|har)\s+(month|week)\b|\b(month|week)[\s-]?(wise|ly|on month)\b"
    r"|\bmahine[\s-]?wise\b|\btrend\b|\bover time\b"
)
METRICS = {
    "leads": ("Leads", "number"),
    "won_deals": ("Deals won", "number"),
    "won_value": ("Won value", "money"),
}


def metric_in(question: str) -> str:
    q = question.casefold()
    if re.search(r"\bleads?\b", q) and not re.search(r"\b(won|sales|revenue|deals?)\b", q):
        return "leads"
    if re.search(r"\b(how many|number of|count)\b", q) and re.search(r"\bdeals?\b", q):
        return "won_deals"
    return "won_value"


async def by_month(db: AsyncSession, c: engine.Ctx, p: AskedPeriod | None, question: str) -> Report:
    """A measure month by month (or week by week for a short period). With no period asked,
    the last six months, this one to today."""
    if p is None:
        start = cal.month_start(c.today)
        for _ in range(5):
            start = cal.month_start(start - timedelta(days=1))
        p = AskedPeriod("custom", "the last 6 months", start, c.today)
    weekly = re.search(r"\bweek", question.casefold()) or (p.end - p.start).days <= 45
    bucket: engine.Bucket = "week" if weekly else "month"
    metric = metric_in(question)
    label, kind = METRICS[metric]
    points = await engine.trend(db, at(c, p), metric, bucket)

    def name(d: date) -> str:
        if bucket == "month":
            return f"{rp.MONTHS[d.month - 1]} {d.year}"
        return f"Week of {d.day} {rp.MONTHS[d.month - 1]}"

    rows = [
        {
            "_key": d.isoformat(),
            "when": name(d),
            "value": rp.num(v) if kind == "money" else int(v or 0),
        }
        for d, v in points
    ]
    return Report(
        kind=f"{metric}_by_{bucket}",
        title=f"{label} by {bucket}, {p.label}",
        period=p.out(),
        columns=[Col(key="when", label=bucket.title()), Col(key="value", label=label, type=kind)],  # type: ignore[arg-type]
        rows=rows,
        totals={"when": "Total", "value": _sum(rows, "value")},
        chart=ReportChart(type="line" if len(rows) > 2 else "bar", x="when", y="value"),
        asOf=rp.now(),
        note="Won value is before GST, in the month each deal was won."
        if metric == "won_value"
        else None,
    )


# ── From the AI's tool results ──
AGENT_PERIODS: dict[str, rp.PeriodKind] = {
    "today": "today",
    "yesterday": "yesterday",
    "this_week": "this_week",
    "last_week": "last_week",
    "this_month": "this_month",
    "last_month": "last_month",
    "this_quarter": "this_quarter",
    "last_quarter": "last_quarter",
    "this_financial_year": "this_fy",
    "last_financial_year": "last_fy",
}


def agent_period(c: engine.Ctx, period: str) -> AskedPeriod:
    return rp.named(AGENT_PERIODS.get(period, "this_month"), c.today, c.clock.fiscal_year_start)


async def from_figures(db: AsyncSession, c: engine.Ctx, args: dict[str, Any]) -> Report | None:
    """The report for a crm_figures call the model made, worked out again by Janus."""
    measure = str(args.get("measure") or "won")
    group = str(args.get("group_by") or "none")
    p = agent_period(c, str(args.get("period") or "this_month"))
    pc = at(c, p)
    if group == "rep":
        return await sales_by_rep(db, pc, p, await engine.reps(db, pc))
    if group == "stage":
        lines, slipped, undated = await engine.pipeline(db, pc)
        return await pipeline_by_stage(pc, lines, slipped, undated)
    if group == "source":
        return await by_source(db, pc, p, await engine.sources(db, pc), conversion=measure == "won")
    if measure == "losses":
        return await losses(db, pc, p, await engine.losses(db, pc))
    if measure in ("won", "pipeline", "leads"):
        this_month = p.kind == "this_month"
        return await summary(
            db,
            pc,
            p,
            await engine.period_summary(db, pc),
            await engine.now_summary(db, pc),
            await engine.target(db, pc) if this_month else None,
        )
    return None


def from_records(listed: dict[str, Any]) -> Report | None:
    """The list a list_records call gave, as a table: the records the model was shown."""
    records = [r for r in listed.get("records", []) if isinstance(r, dict)]
    if not records:
        return None
    deals = records[0].get("kind") == "deal"
    rows = []
    for r in records:
        row: dict[str, Any] = {
            "_key": f"{r.get('kind')}-{r.get('id')}",
            "_href": r.get("href"),
            "name": r.get("label"),
            "stage": str(r.get("stage") or "").replace("_", " ").title(),
            "owner": r.get("owner"),
        }
        if deals:
            row["customer"] = r.get("customer")
            row["amount"] = float(r["amount"]) if r.get("amount") not in (None, "") else None
            row["when"] = r.get("expectedCloseAt")
        else:
            row["customer"] = r.get("company")
            row["source"] = _source_label(str(r.get("source") or ""))
            row["when"] = r.get("nextFollowUpOn")
        rows.append(row)
    columns = [
        Col(key="name", label="Deal" if deals else "Lead"),
        Col(key="customer", label="Customer" if deals else "Company"),
        Col(key="stage", label="Stage"),
    ]
    if deals:
        columns.append(Col(key="amount", label="Amount", type="money"))
    else:
        columns.append(Col(key="source", label="Source"))
    columns += [
        Col(key="owner", label="Owner"),
        Col(key="when", label="Expected close" if deals else "Next follow-up", type="date"),
    ]
    total = int(listed.get("total") or len(rows))
    return Report(
        kind="deals_list" if deals else "leads_list",
        title=("Deals" if deals else "Leads")
        + (f": {len(rows)} of {total}" if total > len(rows) else ""),
        period=None,
        columns=columns,
        rows=rows,
        totals={"name": "Total", "amount": _sum(rows, "amount")} if deals else None,
        chart=ReportChart(type="bar", x="name", y="amount") if deals else None,
        source="ai",
        asOf=rp.now(),
    )


async def from_agent(
    db: AsyncSession, c: engine.Ctx, looked: list[tuple[str, dict[str, Any], Any]]
) -> Report | None:
    """The report for what the model last looked up: crm_figures worked out again by Janus, or
    the records list_records gave it. None when it looked up nothing a table shows."""
    for name, args, result in reversed(looked):
        if isinstance(result, dict) and "error" in result:
            continue
        found: Report | None = None
        if name == "crm_figures":
            found = await from_figures(db, c, args)
        elif name == "list_records" and isinstance(result, dict):
            found = from_records(result)
        if found is not None:
            return found.model_copy(update={"source": "ai"})
    return None
