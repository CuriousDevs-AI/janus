"""The CRM's AI assistant (Janus Intelligence in CRM & Sales).

Answers a salesperson's questions from their own CRM: a rep's own leads and deals, a manager's
team's, an owner's everyone's (the same scope as every CRM screen). It never needs the
Portfolio's company-wide figures, which hold money and payroll a rep may not see.

Without an AI key, it recognises the common questions (in English or Hinglish) and answers from
the records, listing them with links. With the company's key every question goes to the model
with tools (crm/ai_agent): what the rules found for a question they recognise is given to it as a
fact, with the company's Sales knowledge the asker may read, so it can answer what the rules
alone cannot ("which rep has the most open pipeline, and the biggest deal?"). Nothing is
invented. When the provider fails or is rate-limited the rules answer, and the answer says so
(`fallback`); a rules answer is never labelled as the model's.

Asked to do sales work ("add a call task for Sharma tomorrow 11am"), it proposes the change as a
card the person approves (crm/ai_actions): the rules planner (crm/action_rules) without a key,
the model with tools (crm/ai_agent) with one. Requests for work are recognised before questions,
so "add a follow-up task" is a task, not the list of follow-ups.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core import reports as rp
from janus_api.core.errors import ApiError
from janus_api.core.money import inr_exact
from janus_api.core.reports import Report
from janus_api.crm import account, field_security, reports
from janus_api.crm import analytics as engine
from janus_api.crm.account import MONEY
from janus_api.crm.field_security import safe_sort
from janus_api.crm.models import Activity, Contact, Deal, Lead, LeadScore
from janus_api.finance import overview as finance
from janus_api.knowledge import retrieve
from janus_api.knowledge import service as knowledge

if TYPE_CHECKING:
    from janus_api.auth.service import Actor
    from janus_api.crm.action_rules import Needs, Plan
    from janus_api.crm.ai_actions import ActionOut

Intent = Literal[
    "stuck",
    "cold_leads",
    "followups",
    "top_leads",
    "not_contacted",
    "numbers",
    "losses",
    "stages",
    "reps",
    "sources",
    "leads_in",
    "top_customers",
    "trend",
]

_SOURCE_NAMES = (
    r"indiamart|india ?mart|justdial|just ?dial|website|web ?form|whatsapp|meta|facebook"
    r"|instagram|referral|csv|webhook|tradeindia|trade ?india"
)
_PERIOD_WORDS = (
    r"\b(today|aaj|yesterday|this week|last week|this month|last month|is (hafte|mahine)"
    r"|pichh?le (hafte|mahine))\b"
)
_BY_PERSON = (
    r"\b(by|per|each|every|har|for each|across)\s+(sales\s?)?(reps?|salespe\w*|sales ?persons?"
    r"|persons?|people|members?|owners?|executives?|team members?)\b|\brep[\s-]?wise\b"
    r"|\bperson[\s-]?wise\b|\bleader\s?board\b|\bteam[\s-]?wise\b"
    r"|\bwho (has )?(won|sold|closed) (the )?most\b|\bper head\b"
)


@dataclass(frozen=True)
class Rule:
    """An intent applies only when its own words are there (`needs`). The best score wins, and on
    a tie the earlier (more specific) rule does. A common word alone, such as "today" or "sales",
    never decides: "what's the weather today" fits nothing."""

    intent: Intent
    needs: re.Pattern[str]
    weight: int
    boost: re.Pattern[str] | None = None


# Words people use, in English and Hinglish.
RULES: list[Rule] = [
    Rule("trend", reports.BY_MONTH, 5),
    Rule(
        "not_contacted",
        re.compile(
            r"\b(not (been )?(contacted|called)|uncontacted|untouched|contact nahi|no contact"
            r"|waiting|nobody (has )?(contacted|called)|no one (has )?(contacted|called)"
            r"|call nahi|kisi ne call)\b"
        ),
        5,
    ),
    Rule(
        "stuck",
        re.compile(
            r"\b(stuck|stall\w*|slipp\w*|atk\w*|ruk\w*|pending deals?)\b"
            r"|\b(cold|dead|quiet)\s+(open\s+)?deals?\b"
        ),
        4,
        re.compile(r"\bdeals?\b"),
    ),
    Rule(
        "cold_leads",
        re.compile(
            r"\b(cold|dead|quiet|thand\w*|inactive|neglected|ignored|forgotten)\b(\s+\w+)?"
            r"\s+leads?\b|\bleads?\b.*\b(gone cold|no activity|not touched)\b"
        ),
        4,
    ),
    Rule(
        "top_customers",
        re.compile(
            r"\b(top|biggest|best|largest|leading|highest|sabse bad\w*)\b(\s+\d+)?\s+"
            r"(customers?|clients?|accounts?|buyers?|grahak)\b"
            r"|\b(customers?|clients?)\b.*\bby (revenue|value|sales|won)\b"
        ),
        4,
    ),
    # The pipeline by stage; "what stage is it in?" asks about one record.
    Rule(
        "stages",
        re.compile(
            r"\bstages\b|\bstage[\s-]?(wise|report|breakdown)\b|\b(by|per|each|every|har) stage\b"
            r"|\bwhich stage (has|have|holds)\b|\b(pipeline|deals|leads)\b.*\bstage\b"
            r"|\bstage\b.*\b(pipeline|deals|leads)\b"
        ),
        4,
    ),
    Rule("reps", re.compile(_BY_PERSON), 4),
    Rule("top_leads", re.compile(r"\b(top|hot|best|important|priority|sabse|achh?e)\b.*\blead"), 4),
    Rule(
        "followups",
        re.compile(
            r"\b(follow[\s-]?ups?|overdue|due|call karn\w*|calls? to make|remind\w*|tasks?"
            r"|to-?dos?|pending calls?)\b"
        ),
        3,
        re.compile(r"\b(today|aaj|kal|tomorrow)\b"),
    ),
    Rule(
        "leads_in",
        re.compile(
            r"\b(how many|kitne|kitni|number of|count of)\b(\s+\w+){0,2}\s+leads?\b"
            r"|\bleads?\b(\s+\w+){0,3}?\s+(came|come|coming|got|get|received|arrived|aaye|aaya"
            r"|aayi|mile|mila)\b"
            r"|\bnew leads\s+(today|yesterday|this week|aaj)\b"
        ),
        3,
        re.compile(_PERIOD_WORDS),
    ),
    Rule(
        "sources",
        re.compile(
            r"\bsources?\b|\b(from|via|through|on)\s+(" + _SOURCE_NAMES + r")\b"
            r"|\b(" + _SOURCE_NAMES + r")\s+(se|leads?)\b|\bkahan se\b|\b(come|came) from\b"
        ),
        3,
    ),
    Rule(
        "losses",
        re.compile(r"\b(lost|lose|losing|loss(es)?|haar\w*|kyu(n)? gaye|reasons?)\b"),
        3,
    ),
    Rule(
        "numbers",
        re.compile(
            r"\b(pipeline|won|win|wins|revenue|target|sales|sold|booking\w*|kitna|kitni|kitne|bika"
            r"|bik\w*|bech\w*|jeet\w*|jeete|jita|jite|business|how much)\b"
            r"|\b(compare|comparison|vs|versus)\b"
        ),
        2,
    ),
]
QUIET_DAYS = 14
MAX_ITEMS = 10

CAN_ANSWER = [
    "Which deals are stuck?",
    "What follow-ups are due today?",
    "Who are my top leads?",
    "Which new leads have nobody contacted?",
    "How much is in the pipeline, won and against target this month?",
    "What is the pipeline by stage?",
    "How are sales by rep this month?",
    "Where did this week's leads come from?",
    "Who are our top 5 customers?",
    "Why are we losing deals?",
    "What have we won by month this financial year?",
]
CANT_ANSWER = "I can't answer that from your CRM yet. I can answer: "


@dataclass
class Item:
    label: str
    detail: str
    href: str


@dataclass
class Answer:
    text: str
    intent: str | None
    items: list[Item] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    proposals: list[ActionOut] = field(default_factory=list)
    needs: Needs | None = None
    # Why the rules answered although the company has an AI key: "rate_limited",
    # "provider_error" or "budget"; None when nothing fell back.
    fallback: str | None = None
    # The table (and chart) under the answer, worked out by Janus (crm/reports).
    report: Report | None = None
    # Asked to download, draw or copy the report ("export this"): the page does it once.
    report_action: rp.ReportAction | None = None


def _q(question: str) -> str:
    return " ".join(question.casefold().replace("’", "'").split())


# Money the CRM does not hold: "how much" alone must not turn these into deals won.
_NOT_CRM = re.compile(
    r"\b(in (the|our|my) banks?|bank (balance|account)s?|cash (balance|in hand)|salar(y|ies)"
    r"|payroll|gst|tds|expenses?|profits?)\b"
)


def scores(question: str) -> dict[Intent, int]:
    """Each intent whose own words are in the question, with its score."""
    q = _q(question)
    out: dict[Intent, int] = {}
    for rule in RULES:
        if rule.intent == "numbers" and _NOT_CRM.search(q):
            continue
        if rule.needs.search(q):
            out[rule.intent] = rule.weight + (1 if rule.boost and rule.boost.search(q) else 0)
    return out


def intent_of(question: str) -> Intent | None:
    found = scores(question)
    if not found:
        return None
    if "followups" in found and "reps" in found:
        return "followups"  # "overdue follow-ups per rep": the follow-ups, broken down by person
    best = max(found.values())
    return next(rule.intent for rule in RULES if found.get(rule.intent) == best)


# ── The period asked about ──
@dataclass(frozen=True)
class Period:
    label: str
    start: date
    end: date


def asked_period(
    question: str, today: date, fiscal_year_start: str = "04-01"
) -> rp.AskedPeriod | None:
    """The period named in the question (core/reports), or None: this month so far."""
    found = rp.period_in(question, today, fiscal_year_start)
    return None if found is None or found.kind == "this_month" else found


def period_of(question: str, today: date, fiscal_year_start: str = "04-01") -> Period | None:
    """The period named in the question, in the company's days; None: this month so far."""
    found = asked_period(question, today, fiscal_year_start)
    return Period(found.label, found.start, found.end) if found else None


def _in(c: engine.Ctx, period: Period | rp.AskedPeriod | None) -> engine.Ctx:
    return c.at(replace(c.f, start=period.start, end=period.end)) if period else c


SOURCE_ALIASES: dict[str, tuple[str, ...]] = {
    "indiamart": ("indiamart", "india mart"),
    "justdial": ("justdial", "just dial"),
    "tradeindia": ("tradeindia", "trade india"),
    "website": ("website", "web form", "webform"),
    "whatsapp": ("whatsapp",),
    "meta_lead_ads": ("meta", "facebook"),
    "instagram_dm": ("instagram",),
    "referral": ("referral",),
    "csv_import": ("csv",),
    "webhook": ("webhook",),
}


def source_label(key: str) -> str:
    from janus_api.crm.schemas import _SOURCE_LABELS

    named = {"justdial": "JustDial", "tradeindia": "TradeIndia"}
    return named.get(key) or _SOURCE_LABELS.get(key) or key.replace("_", " ").title()


def source_in(question: str) -> str | None:
    q = _q(question)
    for key, words in SOURCE_ALIASES.items():
        if any(re.search(rf"\b{re.escape(w)}\b", q) for w in words):
            return key
    return None


def _n(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else many or one + 's'}"


def _quiet_deal_ids(c: engine.Ctx) -> engine.IdSet:
    """Open deals in reach past their close date, or with nothing done for QUIET_DAYS days."""
    since = c.now - timedelta(days=QUIET_DAYS)
    touched = exists(
        select(Activity.id).where(
            Activity.tenant_id == Deal.tenant_id,
            or_(Activity.deal_id == Deal.id, Activity.lead_id == Deal.lead_id),
            or_(Activity.completed_at >= since, Activity.created_at >= since),
        )
    )
    return engine.open_deal_ids(c).where(
        or_(
            Deal.expected_close_at < c.today,
            and_(Deal.updated_at < since, ~touched),
        )
    )


async def _rows(
    db: AsyncSession, c: engine.Ctx, kind: engine.Kind, ids: engine.IdSet, order: list[int] | None
) -> list[Item]:
    st = await engine.stages(db, c.tenant_id)
    rows = await engine.drill_rows(db, c, kind, ids, 0, 200, st)
    if order is not None:
        rank = {i: n for n, i in enumerate(order)}
        rows.sort(key=lambda r: rank.get(r.id, len(rank)))
    shown = rows[:MAX_ITEMS]
    with_whom = await _with_whom(db, c, [r.id for r in shown]) if kind == "activity" else {}
    out = []
    for r in shown:
        amount = engine.rupees(Decimal(r.amount)) if r.amount else ""
        if kind == "activity":
            # The customer the task is with, then who does it: "Priya Nair" alone read as the
            # person to call (Intelligence QA, 30 Nov 2026).
            who = with_whom.get(r.id)
            bits = [
                r.detail,
                r.stage or "",
                f"with {who}" if who else "",
                f"assigned to {r.owner}" if r.owner else "",
            ]
        else:
            bits = [r.detail, r.stage or "", amount, r.owner or ""]
        out.append(Item(r.title, " · ".join(b for b in bits if b), r.href))
    return out


async def _with_whom(db: AsyncSession, c: engine.Ctx, ids: list[int]) -> dict[int, str]:
    """The customer (or lead's customer) each task is with."""
    if not ids:
        return {}
    lead_contact = (
        select(Lead.contact_id)
        .where(Lead.tenant_id == Activity.tenant_id, Lead.id == Activity.lead_id)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(Activity.id, Contact.name, Contact.company)
        .join(
            Contact,
            (Contact.tenant_id == Activity.tenant_id)
            & (Contact.id == func.coalesce(Activity.contact_id, lead_contact)),
        )
        .where(Activity.tenant_id == c.tenant_id, Activity.id.in_(ids))
    )
    return {int(i): str(name or company) for i, name, company in rows.all() if name or company}


async def _by_person(db: AsyncSession, ids: engine.IdSet) -> dict[int | None, int]:
    """Open tasks among `ids`, counted by the person they are assigned to."""
    rows = await db.execute(
        select(Activity.assigned_to, func.count())
        .where(Activity.id.in_(ids))
        .group_by(Activity.assigned_to)
    )
    return {(int(k) if k is not None else None): int(n) for k, n in rows.all()}


async def _followups(db: AsyncSession, c: engine.Ctx, question: str, who: str | None) -> Answer:
    due = await engine.follow_ups(db, c)
    today, overdue = engine.due_today_ids(c), engine.overdue_activity_ids(c)
    leads = engine.lapsed_followup_ids(c)
    if re.search(_BY_PERSON, _q(question)):
        late_by = await _by_person(db, overdue)
        today_by = await _by_person(db, today)
        names = await engine.names(db)
        people = sorted(set(late_by) | set(today_by), key=lambda p: (p is None, -late_by.get(p, 0)))
        items = [
            Item(
                names.get(p, "A former member") if p is not None else "Nobody",
                f"{late_by.get(p, 0)} overdue · {today_by.get(p, 0)} due today",
                "/activities",
            )
            for p in people
        ]
        text = (
            f"Open tasks by person: {_n(due.overdue, 'overdue task')} and {due.today} due today"
            " in all."
            if items
            else "Nobody has a task overdue or due today."
        )
        if c.scope.owners is not None and len(c.scope.owners) <= 1:
            text = "I can only show your own figures. " + text
        report = await reports.followups_by_person(c, people, late_by, today_by, names)
        return Answer(
            text,
            "followups",
            items[:MAX_ITEMS],
            [text, *(f"{i.label}: {i.detail}" for i in items)],
            report=report,
        )
    items = (
        await _rows(db, c, "activity", overdue, None)
        + await _rows(db, c, "activity", today, None)
        + await _rows(db, c, "lead", leads, None)
    )
    parts = [
        _n(due.overdue, "overdue task") if due.overdue else "",
        f"{due.today} due today" if due.today else "",
        f"{_n(due.lapsed_leads, 'lead')} past the follow-up date" if due.lapsed_leads else "",
    ]
    said = [p for p in parts if p]
    subject = f"{who} has" if who else "You have"
    text = (
        f"{subject} " + ", ".join(said[:-1]) + (" and " if len(said) > 1 else "") + said[-1] + "."
        if said
        else "Nothing is due today and nothing is overdue."
    )
    return Answer(text, "followups", items[:MAX_ITEMS], [text])


async def _leads_by_source(
    db: AsyncSession, c: engine.Ctx, question: str, intent: Intent, period: rp.AskedPeriod | None
) -> Answer:
    when = period.label if period else "this month"
    found = await engine.sources(db, c)
    conversion = intent == "sources" and bool(
        re.search(r"\b(conver\w*|win rate|won|closing rate)\b", _q(question))
    )
    report = await reports.by_source(
        db, c, period, found, conversion=conversion, compare_on=rp.wants_compare(question)
    )
    lines = [line for line in found if line.leads]
    total = sum(line.leads for line in lines)
    items = [
        Item(
            source_label(line.source),
            f"{_n(line.leads, 'lead')} · {line.won} won"
            + (f" ({round(line.won * 100 / line.leads)}%)" if line.leads else ""),
            "/leads",
        )
        for line in lines
    ]
    facts = [f"{i.label}: {i.detail}" for i in items]
    asked = source_in(question)
    if asked is not None:
        n = next((line.leads for line in lines if line.source == asked), 0)
        label = source_label(asked)
        text = (
            f"{_n(n, 'lead')} came from {label} {when}."
            if n
            else f"No lead came from {label} {when}."
        )
        if total and total != n:
            text += f" All {_n(total, 'lead')} {when}, by source:"
        return Answer(text, intent, items, [text, *facts], report=report if total else None)
    if not total:
        return Answer(f"No lead came in {when}.", intent, [], [], report=report)
    if intent == "sources":
        text = f"{_n(total, 'lead')} came in {when}, by source, with how many were won:"
    else:
        text = f"{_n(total, 'lead')} came in {when}. By source:"
    return Answer(text, intent, items, [text, *facts], report=report)


async def _stages(db: AsyncSession, c: engine.Ctx, who: str | None) -> Answer:
    lines, slipped, undated = await engine.pipeline(db, c)
    if not lines:
        return Answer("There are no open deals in your view right now.", "stages", [], [])
    report = await reports.pipeline_by_stage(c, lines, slipped, undated)
    deals = sum(line.deals for line in lines)
    value = sum((line.value for line in lines), Decimal(0))
    items = [
        Item(
            line.label,
            f"{_n(line.deals, 'deal')} · ₹{_inr(line.value)} (weighted ₹{_inr(line.weighted)})",
            "/deals",
        )
        for line in lines
    ]
    subject = f"{who} has" if who else "You have"
    text = f"{subject} ₹{_inr(value)} open in {_n(deals, 'deal')}, by stage"
    text += f" ({slipped} past the expected close date):" if slipped else ":"
    return Answer(
        text, "stages", items, [text, *(f"{i.label}: {i.detail}" for i in items)], report=report
    )


async def _reps(
    db: AsyncSession, c: engine.Ctx, period: rp.AskedPeriod | None, compare_on: bool = False
) -> Answer:
    when = period.label if period else "this month"
    lines = await engine.reps(db, c)
    report = await reports.sales_by_rep(db, c, period, lines, compare_on=compare_on)
    items = [
        Item(
            line.name,
            f"{_n(line.leads, 'new lead')} · won {line.won} (₹{_inr(line.won_value)})"
            f" · ₹{_inr(line.open_value)} open"
            + (f" · target ₹{_inr(line.target)}" if line.target else ""),
            "/analytics",
        )
        for line in lines
        if line.leads or line.won or line.open_value or line.open_leads or line.owner_id
    ]
    own = c.scope.owners is not None and len(c.scope.owners) <= 1
    if not items:
        text = f"Nothing was won or came in {when} in your view."
    elif own:
        text = f"I can only show your own figures. Yours, {when}:"
    else:
        text = f"Sales by person, {when}: new leads, deals won and what is open now."
    return Answer(
        text,
        "reps",
        items[:MAX_ITEMS],
        [text, *(f"{i.label}: {i.detail}" for i in items)],
        report=report if items else None,
    )


TOP_N = re.compile(r"\btop\s+(\d{1,2})\b")


async def _top_customers(
    db: AsyncSession, c: engine.Ctx, question: str, period: rp.AskedPeriod | None
) -> Answer:
    when = period.label if period else "this month"
    found = TOP_N.search(_q(question))
    limit = min(max(int(found.group(1)), 1), MAX_ITEMS) if found else 5
    report, top = await reports.top_customers(
        db, c, period, limit, compare_on=rp.wants_compare(question)
    )
    if not top:
        return Answer(
            f"No deal was won {when} in your view, so there are no top customers yet.",
            "top_customers",
        )
    items = [
        Item(name, f"₹{_inr(amount)} won · {_n(n, 'deal')}", f"/customers/{contact}")
        for contact, name, amount, n in top
    ]
    text = f"Your top {_n(len(items), 'customer')} {when}, by the value of deals won:"
    return Answer(
        text,
        "top_customers",
        items,
        [text, *(f"{i.label}: {i.detail}" for i in items)],
        report=report,
    )


async def _cold_leads(db: AsyncSession, c: engine.Ctx) -> Answer:
    since = c.now - timedelta(days=QUIET_DAYS)
    touched = exists(
        select(Activity.id).where(
            Activity.tenant_id == Lead.tenant_id,
            Activity.lead_id == Lead.id,
            Activity.deleted_at.is_(None),
            or_(Activity.completed_at >= since, Activity.created_at >= since),
        )
    )
    ids = select(Lead.id).where(
        *engine.lead_where(c),
        Lead.stage.in_(engine.OPEN_LEAD_STAGES),
        Lead.created_at < since,
        ~touched,
    )
    n = await engine._count(db, ids)
    items = await _rows(db, c, "lead", ids, None)
    text = (
        f"{_n(n, 'open lead has', 'open leads have')} had nothing done for {QUIET_DAYS} days:"
        if n
        else f"No open lead has gone {QUIET_DAYS} days without a call, chat or task."
    )
    return Answer(text, "cold_leads", items, [text])


async def rules(
    db: AsyncSession,
    c: engine.Ctx,
    intent: Intent,
    question: str = "",
    who: str | None = None,
) -> Answer:
    """The answer from the records alone. `who`: the person asked about, when not the asker."""
    period = asked_period(question, c.today, c.clock.fiscal_year_start)
    compare_on = rp.wants_compare(question)
    if intent == "trend":
        report = await reports.by_month(db, c, period, question)
        values = [r["value"] for r in report.rows]
        best = max(report.rows, key=lambda r: r["value"]) if any(values) else None
        text = f"{report.title}:" + (
            f" the best was {best['when']}." if best and len(report.rows) > 1 else ""
        )
        if not any(values):
            text = f"{report.title}: nothing yet in your view."
        return Answer(text, intent, [], [text], report=report)
    if intent == "followups":
        return await _followups(db, c, question, who)
    if intent in ("leads_in", "sources"):
        return await _leads_by_source(db, _in(c, period), question, intent, period)
    if intent == "stages":
        return await _stages(db, c, who)
    if intent == "reps":
        return await _reps(db, _in(c, period), period, compare_on)
    if intent == "top_customers":
        return await _top_customers(db, _in(c, period), question, period)
    if intent == "cold_leads":
        return await _cold_leads(db, c)
    if intent == "stuck":
        ids = _quiet_deal_ids(c)
        n = await engine._count(db, ids)
        items = await _rows(db, c, "deal", ids, None)
        text = (
            f"{n} open {'deal is' if n == 1 else 'deals are'} stuck: past the expected close date,"
            f" or nothing done for {QUIET_DAYS} days."
            if n
            else f"No deal is stuck: every open deal had something done in the last {QUIET_DAYS}"
            " days and none is past its close date."
        )
        return Answer(text, intent, items, [text])
    if intent == "top_leads":
        open_leads = select(Lead.id).where(
            *engine.lead_where(c), Lead.stage.in_(engine.OPEN_LEAD_STAGES)
        )
        # Lead score hidden for the asker's role (field access): ranking by it would still tell
        # it, so the list falls back to the next follow-up, then the newest, and says so.
        by_score = safe_sort("score") is not None
        query = select(Lead.id).where(Lead.id.in_(open_leads))
        if by_score:
            query = query.outerjoin(
                LeadScore,
                (LeadScore.lead_id == Lead.id) & (LeadScore.tenant_id == Lead.tenant_id),
            ).order_by(LeadScore.score.desc().nulls_last(), Lead.created_at.desc())
        else:
            query = query.order_by(
                Lead.next_follow_up_on.asc().nulls_last(), Lead.created_at.desc()
            )
        ranked = (await db.execute(query.limit(MAX_ITEMS))).scalars().all()
        order = [int(i) for i in ranked]
        items = await _rows(db, c, "lead", select(Lead.id).where(Lead.id.in_(order)), order)
        how = (
            "by lead score, then the newest"
            if by_score
            else "by next follow-up, then the newest (lead score is hidden for your role)"
        )
        text = (
            f"Your top {len(items)} open leads, {how}:"
            if items
            else "There are no open leads in your view right now."
        )
        return Answer(text, intent, items, [text])
    if intent == "not_contacted":
        ids = engine.not_contacted_ids(c)
        n = await engine._count(db, ids)
        items = await _rows(db, c, "lead", ids, None)
        text = (
            f"{n} new {'lead has' if n == 1 else 'leads have'} come in this month with no call,"
            " chat or email from anyone yet."
            if n
            else "Every lead that came in this month has been contacted."
        )
        return Answer(text, intent, items, [text])
    if intent == "losses":
        lc = _in(c, period)
        lines = await engine.losses(db, lc)
        when = period.label if period else "this month"
        report = await reports.losses(db, lc, period, lines, compare_on=compare_on)
        if not lines:
            return Answer(f"Nothing was lost {when}.", intent, [], [], report=report)
        facts = [
            f"{line.label}: {line.deals} deals and {line.leads} leads lost,"
            f" {engine.money(line.value)} rupees"
            for line in lines[:5]
        ]
        top = lines[0]
        text = f"Most losses {when} are “{top.label}” ({top.deals + top.leads} of them)."
        return Answer(text, intent, [], facts, report=report)
    when = period.label if period else "this month"
    summary = await engine.period_summary(db, _in(c, period))
    now = await engine.now_summary(db, c)
    # Targets are monthly: shown for this month only.
    target = await engine.target(db, c) if period is None else None
    goal = target.target if target else None
    facts = [
        f"Won {when}: {summary.deals_won} deals, ₹{_inr(summary.won_value)}",
        f"Open pipeline now: {now.open_deals} deals, ₹{_inr(now.open_value)}"
        f" (weighted ₹{_inr(now.weighted)})",
        f"New leads {when}: {summary.leads_in}",
    ]
    if target is not None:
        facts += [
            f"Target this month: ₹{_inr(goal)}" if goal else "No target set",
            f"On track for ₹{_inr(target.on_track)} by month end, at this month's pace"
            if target.on_track is not None
            else "Too early in the month to project a pace",
        ]
    subject = f"{who} has" if who else "you have"
    text = (
        f"{when[0].upper() + when[1:]} {subject} won ₹{_inr(summary.won_value)} from"
        f" {_n(summary.deals_won, 'deal')}"
        + (f" against a target of ₹{_inr(goal)}" if goal else "")
        + f"; ₹{_inr(now.open_value)} is open in {_n(now.open_deals, 'deal')}."
    )
    report = await reports.summary(
        db,
        _in(c, period),
        period,
        summary,
        now,
        target,
        target_asked=bool(re.search(r"\btarget\b", _q(question))),
        compare_on=compare_on,
    )
    if compare_on and report.compare:
        won = next(r for r in report.compare.rows if r["_key"] == "won")
        text += (
            f" Against {report.compare.period.label}: {_n(won['prev_count'] or 0, 'deal')}"
            f" won for ₹{_inr(Decimal(str(won['prev_amount'] or 0)))}."
        )
    return Answer(text, "numbers", [], facts, report=report)


def _inr(value: Decimal | None) -> str:
    return engine.rupees(value or Decimal(0)).removeprefix("₹")


FALLBACK_NOTES = {
    "rate_limited": "The AI provider's rate limit was reached, so Janus rules answered this."
    " Try again in a minute.",
    "provider_error": "The AI provider did not answer, so Janus rules answered this.",
    "budget": "This month's AI budget is used up, so Janus rules answered this.",
}


def fallback_of(error: ApiError) -> str:
    if error.code == "ai_rate_limited":
        return "rate_limited"
    if error.code == "ai_budget_reached":
        return "budget"
    return "provider_error"


async def _planned(db: AsyncSession, actor: Actor, c: engine.Ctx, plan: Plan) -> Answer:
    """The rules planner's answer, with its proposals kept for the asker to approve."""
    from janus_api.ai import chats
    from janus_api.crm import ai_actions as acts

    asker = await acts.asker_for(db, actor, c.scope)
    proposals = []
    if plan.drafts:
        try:
            async with db.begin_nested():
                proposals = await acts.propose(
                    db,
                    asker,
                    plan.drafts,
                    source="rules",
                    conversation_id=await chats.conversation_id(
                        db, asker.tenant_id, asker.user_id, "crm-sales"
                    ),
                )
        except ApiError as error:
            return Answer(error.message, plan.kind)
    return Answer(plan.text, plan.kind, proposals=proposals, needs=plan.needs)


async def named_person(db: AsyncSession, c: engine.Ctx, question: str) -> tuple[int, str] | None:
    """A member other than the asker named in the question (by full or first name), if one is.
    A first name two members share is not enough to tell which: then nobody is taken as named."""
    q = _q(question)
    found: list[tuple[int, str]] = []
    first: list[tuple[int, str]] = []
    for person_id, name in (await engine.names(db)).items():
        if person_id == c.scope.user_id or not name.strip():
            continue
        if re.search(rf"\b{re.escape(_q(name))}\b", q):
            found.append((person_id, name))
            continue
        word = _q(name).split()[0]
        if len(word) >= 3 and re.search(rf"\b{re.escape(word)}\b", q):
            first.append((person_id, name))
    if len(found) == 1:
        return found[0]
    return first[0] if not found and len(first) == 1 else None


# Invoices, payments and dues are Finance's, not the CRM's: asked about them, Janus answers from
# Finance for a role that handles money and says where to look for any other, never "none".
INVOICE_WORDS = re.compile(
    r"\b(invoices?|invoiced|bills?|unpaid|dues|owes?|owed|owing|receivables?|payments?(?!\s+terms?\b)"
    r"|udh(a)?ar\w*|baa?ki|outstanding\s+(amount|balance|money))\b"
    r"|\b(not|never|yet to)\s+(been\s+)?paid\b|n't\s+(been\s+)?paid\b"
)
INVOICES_HREF = "/workspace/finance-accounting?view=invoices&workspace=finance-accounting"
NO_INVOICES_FOR_ROLE = (
    "Invoices and payments are kept in Finance & Accounting, and your role does not include them,"
    " so I cannot tell who owes what or whether anything is past due. Ask someone in Finance; a"
    " customer's Account tab says whether their invoices are past due."
)


async def named_customer(db: AsyncSession, c: engine.Ctx, question: str) -> tuple[int, str] | None:
    """The one customer whose full name or company the question holds; the longest name held wins
    ("QA Mrs Kavya Rao" over "Kavya Rao"). Looked for in the whole company, so a customer the
    asker cannot see is not mistaken for a shorter name they can. None when nobody is named, or
    two customers are named equally (two people of one company)."""
    q = _q(question)

    def held(column: Any) -> Any:
        return and_(func.length(column) >= 4, func.strpos(q, func.lower(column)) > 0)

    rows = (
        await db.execute(
            select(Contact.id, Contact.name, Contact.company)
            .where(Contact.tenant_id == c.tenant_id, or_(held(Contact.name), held(Contact.company)))
            .order_by(func.greatest(func.length(Contact.name), func.length(Contact.company)).desc())
            .limit(20)
        )
    ).all()
    best: dict[int, tuple[int, str]] = {}
    for contact_id, name, company in rows:
        length = max(
            (
                len(_q(n))
                for n in (name, company)
                if n and re.search(rf"(?<!\w){re.escape(_q(n))}(?!\w)", q)
            ),
            default=0,
        )
        if length:
            best[int(contact_id)] = (length, name or company)
    if not best:
        return None
    longest = max(length for length, _ in best.values())
    named = [(i, who) for i, (length, who) in best.items() if length == longest]
    return named[0] if len(named) == 1 else None


async def _customer_invoices(
    db: AsyncSession, c: engine.Ctx, permissions: frozenset[str], contact_id: int, who: str
) -> Answer | None:
    """One customer's dues, the same figures as their Account tab; None where the asker cannot
    open that customer."""
    try:
        found = await account.figures(
            db, c.tenant_id, c.scope.user_id, sorted(permissions), contact_id
        )
    except ApiError:
        return None
    if found is None:
        text = f"Finance has no invoice for {who}."
        return Answer(text, "invoices", [], [text])
    if not MONEY & permissions:
        late = (
            f"{who} has {_n(found.overdue_invoices, 'invoice')} past due, the oldest by"
            f" {_n(found.oldest_overdue_days, 'day')}."
            if found.overdue_invoices
            else f"{who} has no invoice past due."
        )
        text = f"{late} Amounts are in Finance & Accounting, which your role does not include."
        return Answer(text, "invoices", [], [text])
    if not found.due:
        text = f"{who} owes nothing: {_n(found.invoices, 'invoice')}, all paid or credited."
        return Answer(text, "invoices", [], [text])
    late = (
        f"{_n(found.overdue_invoices, 'is', 'are')} past due, {inr_exact(found.overdue)}."
        if found.overdue_invoices
        else "none is past due yet."
    )
    text = f"{who} owes {inr_exact(found.due)}; {late}"
    items = [_invoice_item(c, i.number, who, i.due, i.due_date) for i in found.latest if i.due]
    return Answer(text, "invoices", items, [text])


def _invoice_item(c: engine.Ctx, number: str, billed: str, due: int, due_date: date) -> Item:
    return Item(
        f"{number} · {billed}",
        f"{inr_exact(due)} due"
        + (" since " if due_date < c.today else " on ")
        + due_date.strftime("%-d %b %Y"),
        f"{INVOICES_HREF}&q={number}",
    )


async def _invoices(
    db: AsyncSession, c: engine.Ctx, permissions: frozenset[str], question: str
) -> Answer:
    """What customers still owe, from Finance: one customer's dues when the question names them,
    otherwise every customer's, for a role that may see money."""
    customer = await named_customer(db, c, question)
    if customer is not None:
        answer = await _customer_invoices(db, c, permissions, *customer)
        if answer is not None:
            return answer
    if not MONEY & permissions:
        return Answer(NO_INVOICES_FOR_ROLE, "invoices", [], [NO_INVOICES_FOR_ROLE])
    owed = await finance.money(db, c.tenant_id, c.today)
    unpaid = await finance.unpaid_invoices(db, c.tenant_id, MAX_ITEMS)
    if not unpaid.count:
        text = "No invoice is unpaid: every invoice in Finance is paid or credited."
        return Answer(text, "invoices", [], [text])
    late = (
        f"{_n(owed.overdue_invoices, 'is', 'are')} past due, {inr_exact(owed.overdue)}."
        if owed.overdue_invoices
        else "none is past due yet."
    )
    text = (
        f"All customers: {_n(unpaid.count, 'invoice')} unpaid,"
        f" {inr_exact(owed.receivable)} in all; {late}"
    )
    items = [
        _invoice_item(
            c,
            i.number,
            f"{i.company} ({i.customer})" if i.company else i.customer,
            i.due,
            i.due_date,
        )
        for i in unpaid.invoices
    ]
    return Answer(text, "invoices", items, [text])


async def _from_rules(
    db: AsyncSession, c: engine.Ctx, question: str, permissions: frozenset[str] = frozenset()
) -> tuple[Answer, bool]:
    """(the rules answer, whether it is final): another person's figures out of the asker's
    reach are refused here, before any model sees the question, and so are invoices, which the
    model has no figures for."""
    if INVOICE_WORDS.search(_q(question)):
        return await _invoices(db, c, permissions, question), True
    intent = intent_of(question)
    person = await named_person(db, c, question)
    who: str | None = None
    if person is not None:
        person_id, who = person
        if c.scope.owners is not None and person_id not in c.scope.owners:
            text = (
                f"I can only show your own figures, not {who}'s."
                if len(c.scope.owners) <= 1
                else f"I can only show figures for your team, and {who} is not in it."
            )
            return Answer(text, intent), True
        c = c.at(replace(c.f, owners=(person_id,), unassigned=False))
        intent = intent or "numbers"
    if intent is None:
        return Answer(CANT_ANSWER + " · ".join(CAN_ANSWER), None), False
    return await rules(db, c, intent, question, who), False


async def _knowledge(db: AsyncSession, question: str, permissions: list[str]) -> str:
    """The company's Sales knowledge this person may read, as numbered passages."""
    from janus_api.knowledge import areas

    readable = [
        a for a in ("crm-sales", "customer-support", "company") if areas.may_read(a, permissions)
    ]
    hits = (
        await retrieve.search(
            db,
            question,
            limit=4,
            areas=readable,
            hide_internal=areas.hidden_internal(permissions),
        )
    ).hits
    passages, _ = knowledge.numbered(knowledge.hits_as_read(hits, field_security.current().hidden))
    return passages


async def on_last_report(db: AsyncSession, c: engine.Ctx, action: rp.ReportAction) -> Answer:
    """The newest report in the asker's own chat, to download, draw or copy again."""
    from janus_api.ai import chats

    turns = await chats.history(db, c.tenant_id, c.scope.user_id, "crm-sales")
    last = rp.last_report(turns)
    if last is None:
        return Answer(rp.NO_REPORT_TEXT, "report_action")
    return Answer(rp.acted(last, action), "report_action", report=last, report_action=action)


def without_table(text: str) -> str:
    """The model sometimes repeats the report as a markdown table although Janus draws it under the
    answer; keep its sentences and drop the copy."""
    kept = [line for line in text.splitlines() if not re.match(r"^\s*\|.*\|\s*$", line)]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return out or text


async def _earlier(db: AsyncSession, c: engine.Ctx) -> list[tuple[str, str]]:
    """The asker's own recent questions and answers in this chat, oldest first, as they may read
    them now (a field hidden from them since an answer was given stays out of the model's view)."""
    from janus_api.ai import chats
    from janus_api.crm import ai_agent

    turns = field_security.chat_as_read(
        await chats.history(db, c.tenant_id, c.scope.user_id, "crm-sales"),
        field_security.current().hidden,
    )
    return [
        (str(t.get("question") or ""), str(t.get("answer") or ""))
        for t in turns[-ai_agent.EARLIER_TURNS :]
        if t.get("question") and t.get("answer")
    ]


async def ask(
    db: AsyncSession, c: engine.Ctx, question: str, actor: Actor | None = None
) -> tuple[Answer, str]:
    """(answer, mode): "rules" from the records alone, or "ai" written by the company's model.
    With the asker (`actor`), a request for sales work becomes proposals to approve."""
    from janus_api.crm import action_rules, ai_agent
    from janus_api.crm import ai_actions as acts

    action = rp.action_in(question)
    if actor is None:
        if action and intent_of(question) is None:
            return await on_last_report(db, c, action), "rules"
        read = (await _from_rules(db, c, question))[0]
        read.report_action = action if read.report else None
        return read, "rules"
    asker = await acts.asker_for(db, actor, c.scope)
    # A report or something to do with one ("won value by month", "export this") is a question,
    # never a change to plan, whatever "won" or "export" would suggest to the planner.
    reporting = action is not None or intent_of(question) == "trend"
    plan = None if reporting else await action_rules.plan(db, asker, question)
    answer: Answer | None = None
    if plan is None:
        if action and intent_of(question) is None:
            # "export this", "make a chart", "as Excel": the report already shown, no model call.
            return await on_last_report(db, c, action), "rules"
        answer, final = await _from_rules(db, c, question, frozenset(actor.permissions))
        if final:
            return answer, "rules"
        answer.report_action = action if answer.report else None
    provider = await knowledge.provider(db)
    if provider is None:
        if plan is not None:
            return await _planned(db, actor, c, plan), "rules"
        assert answer is not None
        return answer, "rules"
    facts = ""
    if answer is not None and answer.intent:
        listed = [f"- {i.label}: {i.detail} ({i.href})" for i in answer.items]
        # The model reads the answer as the asker would (crm/field_security).
        facts = field_security.scrub_text(
            "\n".join([answer.text, *answer.facts, *listed]), field_security.current().hidden
        )
    try:
        await knowledge.check_chat_budget(db)
        found = await ai_agent.run(
            db,
            c,
            asker,
            provider,
            question,
            facts=facts,
            knowledge=await _knowledge(db, question, list(actor.permissions)),
            earlier=await _earlier(db, c),
        )
    except ApiError as error:
        if error.code == "ai_unfinished":
            # The model used every call without an answer: never a rules guess at a record.
            if plan is not None:
                return Answer(ai_agent.UNFINISHED, plan.kind), "rules"
            assert answer is not None
            return answer, "rules"
        why = fallback_of(error)
        fallen = await _planned(db, actor, c, plan) if plan else answer
        assert fallen is not None
        fallen.fallback = why
        fallen.text = f"{fallen.text}\n\n({FALLBACK_NOTES[why]})"
        return fallen, "rules"
    proposals: list[ActionOut] = []
    if found.drafts:
        from janus_api.ai import chats

        try:
            async with db.begin_nested():
                proposals = await acts.propose(
                    db,
                    asker,
                    found.drafts,
                    source="ai",
                    conversation_id=await chats.conversation_id(
                        db, asker.tenant_id, asker.user_id, "crm-sales"
                    ),
                )
        except ApiError as error:
            return Answer(error.message, found.drafts[0].kind), "ai"
    items = [Item(r.label, r.stage.replace("_", " ").title(), r.href) for r in found.cited]
    if answer is not None:
        seen = {i.href for i in items}
        items += [i for i in answer.items if i.href not in seen or i.href == "/activities"]
    intent = found.drafts[0].kind if found.drafts else (answer.intent if answer else None)
    # The model picks the report (by the question the rules read, or the figures it looked up);
    # every number in it is Janus's own.
    report = answer.report if answer is not None else None
    if report is None:
        report = await reports.from_agent(db, c, found.looked)
    text = without_table(found.text) if report is not None else found.text
    return Answer(
        acts.with_proposals(text, proposals, found.note),
        intent,
        items[:MAX_ITEMS],
        proposals=proposals,
        report=report,
        report_action=action if report is not None and answer is not None else None,
    ), "ai"
