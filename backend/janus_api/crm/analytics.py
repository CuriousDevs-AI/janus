"""CRM Sales Analytics: the one engine behind every sales figure in Janus.

Every figure is computed for one person's CrmScope (whose records and which workspaces they may
see), in the company's own clock, for a period of whole company days. Periods are turned into a
half-open range of instants, [first day 00:00, day after the last 00:00), and compared against the
raw timestamp columns, so each query is an index range scan and a lead at 23:59:59 IST on the 31st
belongs to that month, one at 00:00:00 IST on the 1st to the next.

Each metric is built as a set of record ids (`*_ids` functions). Its number is a count or a sum
over that set, and its drill-down is the same set listed, so a figure and the records behind it can
never disagree. The CRM Overview, Business Reports, the scheduled report emails, the Portfolio and
the Advisor all read their sales figures from here.

Rules every figure follows:
- A rep's figures are their own records. The shared pool of unassigned leads is counted only for
  people who may hand leads out (leads:assign) or see the whole company, and then as its own
  "Unassigned" row, never as anyone's work.
- A deal is credited by its split (amount × share) when it has one, else wholly to its own owner,
  else to its lead's owner. A company total is always the deal amount, never a sum of shares.
- Amounts are rupees before GST, as deals store them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from statistics import median
from typing import Any, Literal

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    and_,
    case,
    exists,
    extract,
    false,
    func,
    literal_column,
    or_,
    select,
    text,
    true,
    union,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql import Select

from janus_api.core import calendar as cal
from janus_api.core.errors import ApiError
from janus_api.crm import crm_workspace
from janus_api.crm.crm_access import CrmScope
from janus_api.crm.models import (
    Activity,
    Contact,
    CrmQuote,
    CrmWorkspace,
    Deal,
    DealHistory,
    DealSplit,
    Lead,
)
from janus_api.org.overview import CompanyCalendar

# ── Tables migration 0142 adds, described here so the shared models stay as they are ──
_meta = MetaData()
ChatWait = Table(
    "chat_waits",
    _meta,
    Column("id", BigInteger, primary_key=True),
    Column("tenant_id", BigInteger),
    Column("conversation_id", BigInteger),
    Column("connection_id", BigInteger),
    Column("channel", String),
    Column("crm_id", BigInteger),
    Column("lead_id", BigInteger),
    Column("kind", String),
    Column("started_at", DateTime(timezone=True)),
    Column("sla_due_at", DateTime(timezone=True)),
    Column("assigned_user_id", BigInteger),
    Column("answered_at", DateTime(timezone=True)),
    Column("answered_by", BigInteger),
    Column("answered_via", String),
    Column("auto_replied_at", DateTime(timezone=True)),
    Column("closed_unanswered_at", DateTime(timezone=True)),
)
StageHistory = Table(
    "crm_lead_stage_history",
    _meta,
    Column("id", BigInteger, primary_key=True),
    Column("tenant_id", BigInteger),
    Column("lead_id", BigInteger),
    Column("from_stage", String),
    Column("to_stage", String),
    Column("changed_at", DateTime(timezone=True)),
)
Conversations = Table(
    "whatsapp_conversations",
    _meta,
    Column("id", BigInteger, primary_key=True),
    Column("tenant_id", BigInteger),
    Column("contact_id", BigInteger),
    Column("status", String),
    Column("assigned_user_id", BigInteger),
    Column("crm_id", BigInteger),
    Column("awaiting_since", DateTime(timezone=True)),
)
# Columns migration 0142 adds to leads; read through the leads table already in the query.
FIRST_TOUCH = literal_column("leads.first_touched_at", DateTime(timezone=True))
FIRST_TOUCH_KIND = literal_column("leads.first_touch_kind", String)

# ── Definitions ──
OPEN_LEAD_STAGES = ("new", "contacted", "qualified")
CLOSED_DEAL_STAGES = ("won", "lost")
# One definition of a connected call, used on every screen (activities.py uses the same tuple).
CONNECTED_OUTCOMES = ("connected", "interested", "follow_up", "completed")
# Speed-to-lead target: first contact within this many minutes of the lead coming in.
FAST_MINUTES = 60
# The WhatsApp customer-service window: a wait unanswered this long is a missed chat.
MISSED_HOURS = 24

LOST_LABELS = {
    "price": "Price too high",
    "competitor": "Went with a competitor",
    "no_budget": "No budget",
    "no_response": "Stopped responding",
    "timing": "Not the right time",
    "not_a_fit": "Not a fit",
    "other": "Other",
}

# Each figure's exact definition, shown on hover wherever the figure appears.
DEFINITIONS: dict[str, tuple[str, str]] = {
    "leads_in": ("New leads", "Leads that came in during the period, by the day they came in."),
    "contacted_fast": (
        "Contacted within 1 hour",
        "Share of the period's new leads first contacted within 60 minutes of coming in. First "
        "contact is the first chat or email message a person sent, or the first call, meeting "
        "or email logged as done on the lead. Automatic messages do not count.",
    ),
    "contacted_unlogged": (
        "Marked contacted, nothing logged",
        "Leads that came in during the period and were moved to Contacted or further, but with "
        "no call, meeting, email or chat reply from a person recorded. Speed to lead cannot "
        "count them until the contact is logged.",
    ),
    "target": (
        "This month's target",
        "Won value so far this month against the bookings target set in Goals (the person's, "
        "the workspace's or the company's, as the filters show). On track: won so far ÷ days "
        "gone × days in the month.",
    ),
    "closing": (
        "Closing this month",
        "Open deals whose expected close date is from today to the month's end, at full value "
        "and weighted by their stage's probability.",
    ),
    "not_contacted": (
        "Not yet contacted",
        "Leads that came in during the period, still at New, with no call, meeting, email or "
        "chat reply from a person recorded.",
    ),
    "deals_won": ("Deals won", "Deals marked won during the period, by the day they were won."),
    "won_value": (
        "Won value",
        "Total of the deals won during the period, before GST. A split deal counts each "
        "person's share; a company or team total counts the whole deal once.",
    ),
    "deals_lost": ("Deals lost", "Deals marked lost during the period, by the day they were lost."),
    "leads_dropped": (
        "Leads dropped",
        "Leads marked lost during the period that never became a deal.",
    ),
    "win_rate": (
        "Win rate",
        "Deals won ÷ (deals won + deals lost), both counted by the day they closed in the period.",
    ),
    "avg_deal": ("Average deal size", "Won value ÷ deals won in the period, before GST."),
    "cycle": (
        "Sales cycle",
        "Median days from the lead coming in to its deal being won, over deals won in the "
        "period. The average is shown beside it.",
    ),
    "open_pipeline": (
        "Open pipeline",
        "Deals not yet won or lost, as of now, at their full value before GST. Weighted is "
        "each deal's value × its stage's probability in its workspace's pipeline. For one "
        "person or a team, a deal split between people counts only their share and deals "
        "nobody owns are left out, so it can be less than the Deals board.",
    ),
    "overdue_activities": (
        "Overdue tasks",
        "Open calls, meetings, emails and tasks whose due time was before today began.",
    ),
    "overdue_followups": (
        "Overdue follow-ups",
        "Open leads (New, Contacted or Qualified) whose follow-up day is before today.",
    ),
    "speed_to_lead": (
        "Speed to lead",
        "Median time from a lead coming in to its first contact by a person, over the "
        "period's new leads that have been contacted. p90: nine in ten were contacted within "
        "this time.",
    ),
    "frt": (
        "First response time",
        "Median time from a customer's first message on a chat to the first reply a person "
        "sent, over first waits that began in the period and were answered. Clock time, not "
        "business hours. Automatic replies are not counted as responses.",
    ),
    "reply_time": (
        "Reply time",
        "Median time from a customer's message to a person's reply, over every wait (first "
        "and later) that began in the period and was answered.",
    ),
    "sla_met": (
        "Response target met",
        "Waits answered by their reply target (set per number) ÷ waits with a target that has "
        "passed or was answered. Waits on numbers with no target are left out.",
    ),
    "missed": (
        "Missed chats",
        "Waits that began in the period where nobody replied within 24 hours (the WhatsApp "
        "service window), or the chat was closed with the customer still waiting.",
    ),
    "auto_replied": (
        "Automatic replies",
        "Waits that began in the period where a workflow message went out before any person "
        "replied. They are not counted as responses.",
    ),
    "waiting_now": (
        "Waiting now",
        "Chats where the customer is waiting for a person's reply right now, any age.",
    ),
    "funnel": (
        "Conversion funnel",
        "Counts the period's new leads by how far each has got by today. Each step includes "
        "everyone who went further, so a step is never smaller than the next.",
    ),
    "calls": ("Calls logged", "Calls marked done during the period."),
    "connected": (
        "Connected %",
        "Calls done in the period with outcome Connected, Interested, Follow-up or Completed, "
        "÷ calls done in the period.",
    ),
    "on_time": (
        "Done on time",
        "Activities due in the period that were done by the end of their due day ÷ activities "
        "due in the period.",
    ),
    "losses": (
        "Why we lose",
        "Deals lost during the period, and leads lost during the period that never became a "
        "deal, by the reason chosen. Value is the deals' value before GST.",
    ),
    "source_revenue": (
        "Revenue by source",
        "Won value of deals won during the period, by where their lead came from.",
    ),
}

Compare = Literal["previous", "last_year", "none"]


# ── Filters and context ──
@dataclass(frozen=True)
class Filters:
    """What the figures cover: whole company days, both included, and optional narrowing."""

    start: date
    end: date
    owners: tuple[int, ...] | None = None  # the people asked for; None: everyone in scope
    unassigned: bool = False  # the unassigned pool asked for
    sources: tuple[str, ...] | None = None
    channels: tuple[str, ...] | None = None

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def compared(self, how: Compare) -> Filters | None:
        """The period to compare with: the same number of days just before, or a year back."""
        if how == "none":
            return None
        if how == "last_year":
            return replace(self, start=_year_back(self.start), end=_year_back(self.end))
        return replace(
            self, start=self.start - timedelta(days=self.days), end=self.start - timedelta(days=1)
        )


def _year_back(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 29 Feb
        return day.replace(year=day.year - 1, day=28)


@dataclass(frozen=True)
class Ctx:
    scope: CrmScope
    clock: CompanyCalendar
    f: Filters
    owners: tuple[int, ...] | None  # people counted; None: everyone
    pool: bool  # whether leads nobody owns are counted
    start_ts: datetime
    end_ts: datetime
    now: datetime
    today: date

    @property
    def tenant_id(self) -> int:
        return self.scope.tenant_id

    def at(self, f: Filters) -> Ctx:
        return context(self.scope, self.clock, f, may_assign=self.pool or self.owners is None)


def bounds(clock: CompanyCalendar, start: date, end: date) -> tuple[datetime, datetime]:
    """[start 00:00, end + 1 day 00:00) in the company's clock."""
    tz = cal.tz_for(clock.timezone)
    return (
        datetime.combine(start, time.min, tz),
        datetime.combine(end + timedelta(days=1), time.min, tz),
    )


def may_assign(scope: CrmScope, permissions: Sequence[str]) -> bool:
    return scope.owners is None or "leads:assign" in permissions


def context(scope: CrmScope, clock: CompanyCalendar, f: Filters, *, may_assign: bool) -> Ctx:
    """The figures' context. Asking for someone outside one's scope is refused, never zeros."""
    if f.start > f.end:
        raise ApiError("invalid_period", "The period ends before it starts.", 422)
    if f.owners:
        if scope.owners is not None and any(o not in scope.owners for o in f.owners):
            raise ApiError("forbidden", "You can only see figures for your own team.", 403)
        owners: tuple[int, ...] | None = f.owners
        pool = f.unassigned
    elif f.unassigned:
        owners, pool = (), True
    else:
        owners = tuple(scope.owners) if scope.owners is not None else None
        pool = True
    if pool and not may_assign:
        if f.unassigned:
            raise ApiError("forbidden", "Only people who hand out leads see the pool.", 403)
        pool = False
    start_ts, end_ts = bounds(clock, f.start, f.end)
    return Ctx(
        scope=scope,
        clock=clock,
        f=f,
        owners=owners,
        pool=pool,
        start_ts=start_ts,
        end_ts=end_ts,
        now=cal.now_in(clock.timezone),
        today=cal.today_in(clock.timezone),
    )


def company_scope(tenant_id: int, crm_id: int | None = None) -> CrmScope:
    """Everything in the company (or one workspace): for Portfolio, Advisor and the owner's view."""
    return CrmScope(
        tenant_id=tenant_id,
        user_id=0,
        owners=None,
        crm_ids=[crm_id] if crm_id is not None else None,
        include_no_crm=crm_id is None,
    )


# ── Building blocks ──
def _window(column: Any, c: Ctx) -> list[Any]:
    return [column >= c.start_ts, column < c.end_ts]


def _person_ok(column: Any, c: Ctx) -> Any | None:
    """Whether a record's person is counted: one of the people, or nobody when the pool counts."""
    if c.owners is None:
        return None if c.pool else column.is_not(None)
    parts: list[Any] = []
    if c.owners:
        parts.append(column.in_(c.owners))
    if c.pool:
        parts.append(column.is_(None))
    return or_(*parts) if parts else false()


def _sources_ok(column: Any, c: Ctx) -> list[Any]:
    return [column.in_(c.f.sources)] if c.f.sources else []


def lead_where(c: Ctx, lead: Any = Lead) -> list[Any]:
    f: list[Any] = [lead.tenant_id == c.tenant_id, *c.scope.workspace(lead.crm_id)]
    person = _person_ok(lead.owner_id, c)
    if person is not None:
        f.append(person)
    return f + _sources_ok(lead.source, c)


def _has_split(deal: Any) -> Any:
    return exists(
        select(DealSplit.id).where(
            DealSplit.tenant_id == deal.tenant_id, DealSplit.deal_id == deal.id
        )
    )


def _credited_person(deal: Any, lead: Any) -> Any:
    return func.coalesce(deal.owner_id, lead.owner_id)


def deal_where(c: Ctx, deal: Any = Deal, lead: Any = Lead) -> list[Any]:
    """Deals counted (the query joins the deal's lead): one credited to the people counted."""
    f: list[Any] = [deal.tenant_id == c.tenant_id, *c.scope.workspace(deal.crm_id)]
    if not (c.owners is None and c.pool):
        person = _person_ok(_credited_person(deal, lead), c)
        split_in = (
            exists(
                select(DealSplit.id).where(
                    DealSplit.tenant_id == deal.tenant_id,
                    DealSplit.deal_id == deal.id,
                    DealSplit.user_id.in_(c.owners),
                )
            )
            if c.owners
            else None
        )
        has_split = _has_split(deal)
        parts = [and_(~has_split, person if person is not None else true())]
        if c.owners is None:
            parts.append(has_split)
        elif split_in is not None:
            parts.append(split_in)
        f.append(or_(*parts))
    return f + _sources_ok(lead.source, c)


def split_value(amount: Any) -> Any:
    """One split's part of a deal's amount, in whole paise. The running total of the shares is
    what is rounded, so the parts of a deal always add up to it: 1,000.01 split 33.33/33.33/33.34
    is 333.30 + 333.31 + 333.40. Select it over every split of the deal, then filter."""
    upto = func.sum(DealSplit.share_pct).over(
        partition_by=(DealSplit.tenant_id, DealSplit.deal_id), order_by=DealSplit.id
    )
    return func.round(amount * upto / 100, 2) - func.round(
        amount * (upto - DealSplit.share_pct) / 100, 2
    )


def credited(c: Ctx, deal: Any = Deal) -> Any:
    """A deal's value as credited to the people counted (its whole value for everyone)."""
    if c.owners is None:
        return deal.amount
    parts = (
        select(DealSplit.user_id, split_value(deal.amount).label("value"))
        .where(DealSplit.tenant_id == deal.tenant_id, DealSplit.deal_id == deal.id)
        .correlate(deal)
        .subquery()
    )
    share = (
        select(func.sum(parts.c.value))
        .where(parts.c.user_id.in_(c.owners) if c.owners else false())
        .scalar_subquery()
    )
    return case((_has_split(deal), func.coalesce(share, Decimal(0))), else_=deal.amount)


def _deals_from() -> Any:
    return Deal.__table__.join(
        Lead.__table__, and_(Lead.id == Deal.lead_id, Lead.tenant_id == Deal.tenant_id)
    )


def activity_where(c: Ctx) -> list[Any]:
    f: list[Any] = [
        Activity.tenant_id == c.tenant_id,
        Activity.deleted_at.is_(None),
        *c.scope.workspace(Activity.crm_id),
    ]
    if c.owners is not None:
        f.append(Activity.assigned_to.in_(c.owners) if c.owners else false())
    if c.f.sources:
        f.append(
            Activity.lead_id.in_(
                select(Lead.id).where(Lead.tenant_id == c.tenant_id, Lead.source.in_(c.f.sources))
            )
        )
    return f


def wait_person() -> Any:
    """Whose wait it is: who answered it, else who had the chat."""
    return func.coalesce(ChatWait.c.answered_by, ChatWait.c.assigned_user_id)


def wait_where(c: Ctx) -> list[Any]:
    w = ChatWait.c
    f: list[Any] = [w.tenant_id == c.tenant_id, *c.scope.workspace(w.crm_id)]
    person = _person_ok(wait_person(), c)
    if person is not None:
        f.append(person)
    if c.f.channels:
        f.append(w.channel.in_(c.f.channels))
    if c.f.sources:
        f.append(
            w.lead_id.in_(
                select(Lead.id).where(Lead.tenant_id == c.tenant_id, Lead.source.in_(c.f.sources))
            )
        )
    return f


def _minutes(later: Any, earlier: Any) -> Any:
    return extract("epoch", later - earlier) / 60


def _missed(c: Ctx) -> Any:
    w = ChatWait.c
    window = timedelta(hours=MISSED_HOURS)
    return or_(
        and_(
            w.closed_unanswered_at.is_not(None),
            or_(w.answered_at.is_(None), w.answered_at > w.closed_unanswered_at),
        ),
        and_(w.answered_at.is_(None), w.started_at < c.now - window),
        w.answered_at - w.started_at > window,
    )


# ── Workspace stages ──
@dataclass(frozen=True)
class Stages:
    """Each workspace's pipeline: stage order, labels and probabilities (key None: no workspace)."""

    order: dict[int | None, list[str]]
    labels: dict[str, str]
    probability: dict[int | None, dict[str, Decimal]]

    def from_proposal(self, crm_id: int | None) -> list[str]:
        keys = [k for k in self.order.get(crm_id, []) if k != "lost"]
        return keys[keys.index("proposal") :] if "proposal" in keys else []


async def stages(db: AsyncSession, tenant_id: int) -> Stages:
    rows = (
        await db.execute(
            select(CrmWorkspace.id, CrmWorkspace.is_default, CrmWorkspace.pipeline_stages).where(
                CrmWorkspace.tenant_id == tenant_id
            )
        )
    ).all()
    order: dict[int | None, list[str]] = {}
    prob: dict[int | None, dict[str, Decimal]] = {}
    labels: dict[str, str] = {}
    for crm_id, is_default, raw in rows:
        items = list(raw or crm_workspace.DEFAULT_STAGES)
        keys = [str(s["key"]) for s in items]
        p = {str(s["key"]): Decimal(str(s.get("probability", 0))) / 100 for s in items}
        for s in items:
            labels.setdefault(str(s["key"]), str(s.get("label") or s["key"]))
        order[crm_id], prob[crm_id] = keys, p
        if is_default:
            order[None], prob[None] = keys, p
    if None not in order:
        items = list(crm_workspace.DEFAULT_STAGES)
        order[None] = [str(s["key"]) for s in items]
        prob[None] = {str(s["key"]): Decimal(str(s["probability"])) / 100 for s in items}
        for s in items:
            labels.setdefault(str(s["key"]), str(s.get("label") or s["key"]))
    return Stages(order, labels, prob)


def _reached_proposal(deal: Any, st: Stages) -> Any:
    """A deal that has reached the Proposal stage or later, been won, had a quote sent, or once
    stood at a stage from Proposal on."""
    parts: list[Any] = [deal.stage == "won"]
    history = []
    for crm_id, keys in ((k, st.from_proposal(k)) for k in st.order):
        if not keys:
            continue
        here = deal.crm_id.is_(None) if crm_id is None else deal.crm_id == crm_id
        parts.append(and_(here, deal.stage.in_(keys)))
        history.append(
            and_(here, or_(DealHistory.new_value.in_(keys), DealHistory.old_value.in_(keys)))
        )
    if history:
        parts.append(
            exists(
                select(DealHistory.id).where(
                    DealHistory.tenant_id == deal.tenant_id,
                    DealHistory.deal_id == deal.id,
                    DealHistory.field == "stage",
                    or_(*history),
                )
            )
        )
    parts.append(
        exists(
            select(CrmQuote.id).where(
                CrmQuote.tenant_id == deal.tenant_id,
                CrmQuote.deal_id == deal.id,
                or_(
                    CrmQuote.sent_at.is_not(None),
                    CrmQuote.status.in_(("sent", "accepted", "rejected", "expired")),
                ),
            )
        )
    )
    return or_(*parts)


# ── Id sets: every figure is a count or sum over one of these ──
IdSet = Select[Any]


def leads_in_ids(c: Ctx) -> IdSet:
    return select(Lead.id).where(*lead_where(c), *_window(Lead.created_at, c))


def contacted_fast_ids(c: Ctx) -> IdSet:
    return leads_in_ids(c).where(
        FIRST_TOUCH.is_not(None),
        FIRST_TOUCH <= Lead.created_at + timedelta(minutes=FAST_MINUTES),
    )


def not_contacted_ids(c: Ctx) -> IdSet:
    return leads_in_ids(c).where(FIRST_TOUCH.is_(None), Lead.stage == "new")


def contacted_unlogged_ids(c: Ctx, st: Stages) -> IdSet:
    """The period's leads moved to Contacted or further with no contact by a person recorded."""
    return funnel_ids(c, "contacted", st).where(FIRST_TOUCH.is_(None))


def leads_dropped_ids(c: Ctx) -> IdSet:
    return select(Lead.id).where(
        *lead_where(c),
        Lead.stage == "lost",
        *_window(Lead.lost_at, c),
        ~exists(select(Deal.id).where(Deal.tenant_id == Lead.tenant_id, Deal.lead_id == Lead.id)),
    )


def overdue_followup_ids(c: Ctx) -> IdSet:
    return select(Lead.id).where(
        *lead_where(c),
        Lead.stage.in_(OPEN_LEAD_STAGES),
        Lead.next_follow_up_on.is_not(None),
        Lead.next_follow_up_on < c.today,
    )


def _deal_ids(c: Ctx, *where: Any) -> IdSet:
    return select(Deal.id).select_from(_deals_from()).where(*deal_where(c), *where)


def deals_won_ids(c: Ctx) -> IdSet:
    return _deal_ids(c, Deal.stage == "won", *_window(Deal.won_at, c))


def deals_lost_ids(c: Ctx) -> IdSet:
    return _deal_ids(c, Deal.stage == "lost", *_window(Deal.lost_at, c))


def open_deal_ids(c: Ctx) -> IdSet:
    return _deal_ids(c, Deal.stage.not_in(CLOSED_DEAL_STAGES))


def overdue_activity_ids(c: Ctx) -> IdSet:
    start_today, _ = bounds(c.clock, c.today, c.today)
    return select(Activity.id).where(
        *activity_where(c),
        Activity.kind != "note",
        Activity.completed_at.is_(None),
        Activity.due_at < start_today,
    )


def due_today_ids(c: Ctx) -> IdSet:
    """Open calls, meetings and tasks due today, in the company's clock."""
    start, end = bounds(c.clock, c.today, c.today)
    return select(Activity.id).where(
        *activity_where(c),
        Activity.kind != "note",
        Activity.completed_at.is_(None),
        Activity.due_at >= start,
        Activity.due_at < end,
    )


def lapsed_followup_ids(c: Ctx) -> IdSet:
    """Open leads past the follow-up date set on them, with no open task to carry it. A lead's
    date follows its earliest open task, so a lead with one is already counted by that task."""
    open_task = exists(
        select(Activity.id).where(
            Activity.tenant_id == Lead.tenant_id,
            Activity.lead_id == Lead.id,
            Activity.deleted_at.is_(None),
            Activity.kind != "note",
            Activity.completed_at.is_(None),
        )
    )
    return overdue_followup_ids(c).where(~open_task)


@dataclass
class FollowUps:
    """What is due, the one definition every screen and both Janus chats use."""

    today: int  # open tasks due today
    overdue: int  # open tasks whose day has passed
    lapsed_leads: int  # leads past their follow-up date with no open task

    @property
    def late(self) -> int:
        return self.overdue + self.lapsed_leads


async def follow_ups(db: AsyncSession, c: Ctx) -> FollowUps:
    row = await _figures(
        db, _n(due_today_ids(c)), _n(overdue_activity_ids(c)), _n(lapsed_followup_ids(c))
    )
    return FollowUps(today=_int(row[0]), overdue=_int(row[1]), lapsed_leads=_int(row[2]))


def calls_ids(c: Ctx) -> IdSet:
    return select(Activity.id).where(
        *activity_where(c), Activity.kind == "call", *_window(Activity.completed_at, c)
    )


def connected_ids(c: Ctx) -> IdSet:
    return calls_ids(c).where(Activity.outcome.in_(CONNECTED_OUTCOMES))


def _due_day_end(c: Ctx) -> Any:
    """The end of an activity's due day, in the company's clock."""
    tz = c.clock.timezone
    return func.timezone(
        tz, func.date_trunc("day", func.timezone(tz, Activity.due_at)) + timedelta(days=1)
    )


def tasks_due_ids(c: Ctx) -> IdSet:
    """Planned work whose due time has passed: what is still to come is neither on time nor late."""
    return select(Activity.id).where(
        *activity_where(c),
        Activity.kind != "note",
        *_window(Activity.due_at, c),
        Activity.due_at < c.now,
    )


def on_time_ids(c: Ctx) -> IdSet:
    return tasks_due_ids(c).where(
        Activity.completed_at.is_not(None), Activity.completed_at < _due_day_end(c)
    )


def waits_ids(c: Ctx, *where: Any) -> IdSet:
    return select(ChatWait.c.id).where(*wait_where(c), *_window(ChatWait.c.started_at, c), *where)


def frt_ids(c: Ctx) -> IdSet:
    return waits_ids(c, ChatWait.c.kind == "first", ChatWait.c.answered_at.is_not(None))


def replied_ids(c: Ctx) -> IdSet:
    return waits_ids(c, ChatWait.c.answered_at.is_not(None))


def missed_ids(c: Ctx) -> IdSet:
    return waits_ids(c, _missed(c))


def auto_replied_ids(c: Ctx) -> IdSet:
    w = ChatWait.c
    return waits_ids(
        c,
        w.auto_replied_at.is_not(None),
        or_(w.answered_at.is_(None), w.auto_replied_at < w.answered_at),
    )


def sla_measured_ids(c: Ctx) -> IdSet:
    w = ChatWait.c
    return waits_ids(
        c, w.sla_due_at.is_not(None), or_(w.answered_at.is_not(None), w.sla_due_at < c.now)
    )


def sla_met_ids(c: Ctx) -> IdSet:
    w = ChatWait.c
    return sla_measured_ids(c).where(w.answered_at.is_not(None), w.answered_at <= w.sla_due_at)


def waiting_now_ids(c: Ctx) -> IdSet:
    w = ChatWait.c
    conv = Conversations.c
    return select(w.id).where(
        *wait_where(c),
        w.answered_at.is_(None),
        w.closed_unanswered_at.is_(None),
        exists(
            select(conv.id).where(
                conv.id == w.conversation_id,
                conv.awaiting_since == w.started_at,
                conv.status != "closed",
            )
        ),
    )


# Funnel steps, in order; each is the cohort of leads in, narrowed.
FUNNEL_STEPS = [
    ("leads", "Leads in"),
    ("contacted", "Contacted"),
    ("qualified", "Qualified"),
    ("deal", "Deal created"),
    ("proposal", "Proposal or further"),
    ("won", "Won"),
]


def _ever(stage_keys: Sequence[str]) -> Any:
    h = StageHistory.c
    return exists(
        select(h.id).where(
            h.tenant_id == Lead.tenant_id, h.lead_id == Lead.id, h.to_stage.in_(stage_keys)
        )
    )


def funnel_ids(c: Ctx, step: str, st: Stages) -> IdSet:
    d = aliased(Deal)

    def deal(*where: Any) -> Any:
        return exists(
            select(d.id).where(d.tenant_id == Lead.tenant_id, d.lead_id == Lead.id, *where)
        )

    cohort = leads_in_ids(c)
    if step == "leads":
        return cohort
    if step == "contacted":
        return cohort.where(
            or_(
                FIRST_TOUCH.is_not(None),
                Lead.stage.in_(("contacted", "qualified", "converted")),
                _ever(("contacted", "qualified", "converted")),
                deal(),
            )
        )
    if step == "qualified":
        return cohort.where(
            or_(
                Lead.stage.in_(("qualified", "converted")),
                _ever(("qualified", "converted")),
                deal(),
            )
        )
    if step == "deal":
        return cohort.where(deal())
    if step == "proposal":
        return cohort.where(deal(_reached_proposal(d, st)))
    if step == "won":
        return cohort.where(deal(d.stage == "won"))
    if step == "lost":
        return cohort.where(or_(Lead.stage == "lost", deal(d.stage == "lost")))
    raise ApiError("not_found", "Unknown funnel step.", 404)


# ── Small helpers ──
# A figure is one scalar subquery, so a screen's figures go to the database in one round trip
# (`_figures`) instead of one query each: a company with many people or a group of companies
# would otherwise wait on hundreds of round trips in a row.
def _n(ids: IdSet) -> Any:
    return select(func.count()).select_from(ids.subquery()).scalar_subquery()


def _value(c: Ctx, ids: IdSet) -> Any:
    return (
        select(func.coalesce(func.sum(credited(c)), 0))
        .where(Deal.tenant_id == c.tenant_id, Deal.id.in_(ids))
        .scalar_subquery()
    )


async def _figures(db: AsyncSession, *figures: Any) -> Sequence[Any]:
    return (await db.execute(select(*figures))).one()


def _int(value: Any) -> int:
    return int(value or 0)


def _rupees(value: Any) -> Decimal:
    return Decimal(value or 0).quantize(Decimal("0.01"))


def _round(value: Any) -> float | None:
    return round(float(value), 1) if value is not None else None


async def _count(db: AsyncSession, ids: IdSet) -> int:
    return _int(await db.scalar(select(_n(ids))))


async def _won_value(db: AsyncSession, c: Ctx, ids: IdSet) -> Decimal:
    return _rupees(await db.scalar(select(_value(c, ids))))


def money(value: Decimal | int | float | None) -> str:
    return format(Decimal(value or 0).quantize(Decimal("0.01")), ".2f")


def pct(part: int, whole: int) -> float | None:
    return round(part * 100 / whole, 1) if whole else None


async def _percentiles(
    db: AsyncSession, minutes: Any, ids_col: Any, ids: IdSet, *joins: Any
) -> tuple[float | None, float | None, float | None]:
    row = (
        await db.execute(
            select(
                func.percentile_cont(0.5).within_group(minutes),
                func.percentile_cont(0.9).within_group(minutes),
                func.avg(minutes),
            ).where(ids_col.in_(ids), *joins)
        )
    ).one()
    return tuple(round(float(v), 1) if v is not None else None for v in row)  # type: ignore[return-value]


async def names(db: AsyncSession) -> dict[int, str]:
    """Members' names, through app_member_names() so the worker can read them too."""
    rows = await db.execute(text("SELECT id, name FROM app_member_names()"))
    return {int(r.id): str(r.name) for r in rows}


# ── Summary (the KPI row) ──
@dataclass
class Summary:
    leads_in: int
    contacted_fast: int
    not_contacted: int
    contacted_unlogged: int
    deals_won: int
    won_value: Decimal
    deals_lost: int
    leads_dropped: int
    cycle_median: float | None
    cycle_mean: float | None


async def period_summary(db: AsyncSession, c: Ctx, st: Stages | None = None) -> Summary:
    st = st or await stages(db, c.tenant_id)
    won = deals_won_ids(c)
    cycle_days = extract("epoch", Deal.won_at - Lead.created_at) / 86400

    def cycle(measure: Any) -> Any:
        return (
            select(measure)
            .select_from(_deals_from())
            .where(Deal.id.in_(won), Deal.tenant_id == c.tenant_id)
            .scalar_subquery()
        )

    row = await _figures(
        db,
        _n(leads_in_ids(c)),
        _n(contacted_fast_ids(c)),
        _n(not_contacted_ids(c)),
        _n(contacted_unlogged_ids(c, st)),
        _n(won),
        _value(c, won),
        _n(deals_lost_ids(c)),
        _n(leads_dropped_ids(c)),
        cycle(func.percentile_cont(0.5).within_group(cycle_days)),
        cycle(func.avg(cycle_days)),
    )
    return Summary(
        leads_in=_int(row[0]),
        contacted_fast=_int(row[1]),
        not_contacted=_int(row[2]),
        contacted_unlogged=_int(row[3]),
        deals_won=_int(row[4]),
        won_value=_rupees(row[5]),
        deals_lost=_int(row[6]),
        leads_dropped=_int(row[7]),
        cycle_median=_round(row[8]),
        cycle_mean=_round(row[9]),
    )


@dataclass
class Now:
    open_deals: int
    open_value: Decimal
    weighted: Decimal
    overdue_activities: int
    overdue_followups: int


async def now_summary(db: AsyncSession, c: Ctx, st: Stages | None = None) -> Now:
    st = st or await stages(db, c.tenant_id)
    rows = (
        await db.execute(
            select(
                Deal.crm_id,
                Deal.stage,
                func.count(Deal.id),
                func.coalesce(func.sum(credited(c)), 0),
            )
            .where(Deal.tenant_id == c.tenant_id, Deal.id.in_(open_deal_ids(c)))
            .group_by(Deal.crm_id, Deal.stage)
        )
    ).all()
    count, value, weighted = 0, Decimal(0), Decimal(0)
    for crm_id, stage, n, amount in rows:
        count += int(n)
        value += Decimal(amount)
        probs = st.probability.get(crm_id, st.probability[None])
        weighted += Decimal(amount) * probs.get(str(stage), Decimal(0))
    overdue = await _figures(db, _n(overdue_activity_ids(c)), _n(overdue_followup_ids(c)))
    return Now(
        open_deals=count,
        open_value=value.quantize(Decimal("0.01")),
        weighted=weighted.quantize(Decimal("0.01")),
        overdue_activities=_int(overdue[0]),
        overdue_followups=_int(overdue[1]),
    )


# ── Funnel ──
async def funnel(db: AsyncSession, c: Ctx, st: Stages | None = None) -> dict[str, int]:
    st = st or await stages(db, c.tenant_id)
    keys = [*(key for key, _ in FUNNEL_STEPS), "lost"]
    row = await _figures(db, *(_n(funnel_ids(c, key, st)) for key in keys))
    return {key: _int(n) for key, n in zip(keys, row, strict=True)}


# ── Pipeline by stage ──
@dataclass
class StageLine:
    stage: str
    label: str
    deals: int
    value: Decimal
    weighted: Decimal
    # False when a deal sits at a stage its workspace's pipeline does not have (old data): it
    # has no probability, so it adds nothing to the weighted figure until it is moved.
    in_pipeline: bool = True


async def pipeline(db: AsyncSession, c: Ctx) -> tuple[list[StageLine], int, int]:
    """Open deals by stage (in pipeline order), plus how many have slipped or have no close date."""
    st = await stages(db, c.tenant_id)
    rows = (
        await db.execute(
            select(
                Deal.crm_id,
                Deal.stage,
                func.count(Deal.id),
                func.coalesce(func.sum(credited(c)), 0),
            )
            .where(Deal.tenant_id == c.tenant_id, Deal.id.in_(open_deal_ids(c)))
            .group_by(Deal.crm_id, Deal.stage)
        )
    ).all()
    lines: dict[str, StageLine] = {}
    for crm_id, stage, n, amount in rows:
        key = str(stage)
        line = lines.setdefault(
            key, StageLine(key, st.labels.get(key, key.title()), 0, Decimal(0), Decimal(0))
        )
        line.deals += int(n)
        line.value += Decimal(amount)
        line.weighted += Decimal(amount) * st.probability.get(crm_id, st.probability[None]).get(
            key, Decimal(0)
        )
        if key not in st.order.get(crm_id, st.order[None]):
            line.in_pipeline = False
    rank = {k: i for i, k in enumerate(st.order[None])}
    ordered = sorted(lines.values(), key=lambda s: (rank.get(s.stage, 99), s.stage))
    slipped = await _count(db, slipped_ids(c))
    undated = await _count(db, undated_ids(c))
    return ordered, slipped, undated


def stage_ids(c: Ctx, stage: str) -> IdSet:
    return open_deal_ids(c).where(Deal.stage == stage)


def slipped_ids(c: Ctx) -> IdSet:
    return open_deal_ids(c).where(Deal.expected_close_at < c.today)


def undated_ids(c: Ctx) -> IdSet:
    return open_deal_ids(c).where(Deal.expected_close_at.is_(None))


# ── Sources ──
@dataclass
class SourceLine:
    source: str
    leads: int
    contacted_fast: int
    not_contacted: int
    qualified: int
    deals: int
    won: int
    won_value: Decimal
    lost: int
    open: int
    revenue: Decimal  # won in the period, whatever period the lead came in


def source_ids(c: Ctx, source: str, measure: str, st: Stages) -> IdSet:
    one = c.at(replace(c.f, sources=(source,)))
    if measure == "leads":
        return leads_in_ids(one)
    if measure == "contacted_fast":
        return contacted_fast_ids(one)
    if measure == "not_contacted":
        return not_contacted_ids(one)
    if measure in ("qualified", "deal", "won", "lost"):
        return funnel_ids(one, measure, st)
    if measure == "open":
        return leads_in_ids(one).where(
            Lead.stage.in_(OPEN_LEAD_STAGES)
            | exists(
                select(Deal.id).where(
                    Deal.tenant_id == Lead.tenant_id,
                    Deal.lead_id == Lead.id,
                    Deal.stage.not_in(CLOSED_DEAL_STAGES),
                )
            )
        )
    if measure == "revenue":
        return deals_won_ids(one)
    raise ApiError("not_found", "Unknown source figure.", 404)


async def sources(db: AsyncSession, c: Ctx) -> list[SourceLine]:
    st = await stages(db, c.tenant_id)
    seen = (
        (await db.execute(select(Lead.source).where(Lead.id.in_(leads_in_ids(c))).distinct()))
        .scalars()
        .all()
    )
    won_sources = (
        (
            await db.execute(
                select(Lead.source)
                .select_from(_deals_from())
                .where(Deal.id.in_(deals_won_ids(c)))
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    out = []
    for source in sorted(set(seen) | set(won_sources)):
        src = str(source)
        won_lead_ids = source_ids(c, src, "won", st)
        won_value = await db.scalar(
            select(func.coalesce(func.sum(credited(c)), 0)).where(
                Deal.tenant_id == c.tenant_id, Deal.lead_id.in_(won_lead_ids), Deal.stage == "won"
            )
        )
        out.append(
            SourceLine(
                source=src,
                leads=await _count(db, source_ids(c, src, "leads", st)),
                contacted_fast=await _count(db, source_ids(c, src, "contacted_fast", st)),
                not_contacted=await _count(db, source_ids(c, src, "not_contacted", st)),
                qualified=await _count(db, source_ids(c, src, "qualified", st)),
                deals=await _count(db, source_ids(c, src, "deal", st)),
                won=await _count(db, won_lead_ids),
                won_value=Decimal(won_value or 0).quantize(Decimal("0.01")),
                lost=await _count(db, source_ids(c, src, "lost", st)),
                open=await _count(db, source_ids(c, src, "open", st)),
                revenue=await _won_value(db, c, source_ids(c, src, "revenue", st)),
            )
        )
    return sorted(out, key=lambda s: (-s.leads, -s.revenue, s.source))


# ── Rep leaderboard ──
@dataclass
class RepLine:
    owner_id: int | None
    name: str
    leads: int = 0
    open_leads: int = 0
    not_contacted: int = 0
    speed_median: float | None = None
    calls: int = 0
    connected: int = 0
    tasks_due: int = 0
    on_time: int = 0
    won: int = 0
    won_value: Decimal = Decimal(0)
    lost: int = 0
    open_value: Decimal = Decimal(0)
    target: Decimal | None = None


def person_ctx(c: Ctx, person: int | None) -> Ctx:
    f = replace(c.f, owners=(person,) if person is not None else None, unassigned=person is None)
    start_ts, end_ts = c.start_ts, c.end_ts
    return Ctx(
        scope=c.scope,
        clock=c.clock,
        f=f,
        owners=(person,) if person is not None else (),
        pool=person is None,
        start_ts=start_ts,
        end_ts=end_ts,
        now=c.now,
        today=c.today,
    )


REP_MEASURES: dict[str, Callable[[Ctx], IdSet]] = {
    "leads": leads_in_ids,
    "not_contacted": not_contacted_ids,
    "calls": calls_ids,
    "connected": connected_ids,
    "tasks_due": tasks_due_ids,
    "on_time": on_time_ids,
    "won": deals_won_ids,
    "lost": deals_lost_ids,
    "open_deals": open_deal_ids,
}


def open_leads_ids(c: Ctx) -> IdSet:
    return select(Lead.id).where(*lead_where(c), Lead.stage.in_(OPEN_LEAD_STAGES))


REP_MEASURES["open_leads"] = open_leads_ids


async def _people(db: AsyncSession, c: Ctx) -> list[int | None]:
    """Everyone with figures in the period, plus everyone in scope; the pool when it counts."""
    if c.owners is not None:
        people: list[int | None] = list(c.owners)
    else:
        everyone = union(
            select(Lead.owner_id).where(Lead.id.in_(leads_in_ids(c))),
            select(Lead.owner_id).where(Lead.id.in_(open_leads_ids(c))),
            select(_credited_person(Deal, Lead))
            .select_from(_deals_from())
            .where(Deal.id.in_(deals_won_ids(c).union(open_deal_ids(c)))),
            select(DealSplit.user_id).where(
                DealSplit.tenant_id == c.tenant_id,
                DealSplit.deal_id.in_(deals_won_ids(c).union(open_deal_ids(c))),
            ),
            select(Activity.assigned_to).where(
                Activity.id.in_(calls_ids(c).union(tasks_due_ids(c)))
            ),
        )
        found = {int(v) for v in (await db.execute(everyone)).scalars() if v}
        people = [*sorted(found)]
    if c.pool:
        people.append(None)
    return people


def _credits(c: Ctx, ids: Any) -> Any:
    """The deals in `ids`, a row for each person credited with their part of the value (as
    `credited` gives it one person at a time): each split's share, else the whole deal to its
    owner, else to its lead's owner; nobody (the pool) when none of them."""
    shares = (
        select(
            DealSplit.user_id.label("person"),
            Deal.id.label("deal_id"),
            split_value(Deal.amount).label("value"),
        )
        .join(Deal, and_(Deal.id == DealSplit.deal_id, Deal.tenant_id == DealSplit.tenant_id))
        .where(DealSplit.tenant_id == c.tenant_id, DealSplit.deal_id.in_(ids))
    )
    whole = (
        select(
            _credited_person(Deal, Lead).label("person"),
            Deal.id.label("deal_id"),
            Deal.amount.label("value"),
        )
        .select_from(_deals_from())
        .where(Deal.id.in_(ids), ~_has_split(Deal))
    )
    return union_all(shares, whole).subquery()


async def _by_person(db: AsyncSession, query: Select[Any]) -> dict[int | None, Sequence[Any]]:
    """A query grouped by person (first column), as each person's remaining columns."""
    return {row[0]: row[1:] for row in (await db.execute(query)).all()}


async def rep_lines(
    db: AsyncSession, c: Ctx, people: Sequence[tuple[int | None, str]], month: str | None
) -> list[RepLine]:
    """Each person's line (id and label): leads, activities and deals each counted once, grouped
    by person, and the monthly targets in one more query, so the leaderboard costs the same for
    3 people or 3,000. (Every person's figures side by side in one select broke Postgres's
    1,664-column limit at 138 people.)"""
    if not people:
        return []
    g = replace(c, owners=None, pool=True)  # everyone's records, split by person below
    leads_in, open_leads = leads_in_ids(g), open_leads_ids(g)
    leads = await _by_person(
        db,
        select(
            Lead.owner_id,
            func.count().filter(Lead.id.in_(leads_in)),
            func.count().filter(Lead.id.in_(open_leads)),
            func.count().filter(Lead.id.in_(not_contacted_ids(g))),
            func.percentile_cont(0.5)
            .within_group(_minutes(FIRST_TOUCH, Lead.created_at))
            .filter(Lead.id.in_(leads_in), FIRST_TOUCH.is_not(None)),
        )
        .where(Lead.tenant_id == c.tenant_id, or_(Lead.id.in_(leads_in), Lead.id.in_(open_leads)))
        .group_by(Lead.owner_id),
    )
    calls, due = calls_ids(g), tasks_due_ids(g)
    work = await _by_person(
        db,
        select(
            Activity.assigned_to,
            func.count().filter(Activity.id.in_(calls)),
            func.count().filter(Activity.id.in_(connected_ids(g))),
            func.count().filter(Activity.id.in_(due)),
            func.count().filter(Activity.id.in_(on_time_ids(g))),
        )
        .where(Activity.tenant_id == c.tenant_id, or_(Activity.id.in_(calls), Activity.id.in_(due)))
        .group_by(Activity.assigned_to),
    )
    won, lost, open_deals = deals_won_ids(g), deals_lost_ids(g), open_deal_ids(g)
    credit = _credits(c, union(won, lost, open_deals))
    deals = await _by_person(
        db,
        select(
            credit.c.person,
            func.count().filter(credit.c.deal_id.in_(won)),
            func.sum(credit.c.value).filter(credit.c.deal_id.in_(won)),
            func.count().filter(credit.c.deal_id.in_(lost)),
            func.sum(credit.c.value).filter(credit.c.deal_id.in_(open_deals)),
        ).group_by(credit.c.person),
    )
    targets: dict[int, Decimal] = {}
    if month is not None:
        from janus_api.goals.service import person_goals

        named = [person for person, _ in people if person is not None]
        targets = await person_goals(db, c.tenant_id, "bookings", named, month)
    nothing = (None,) * 4
    out = []
    for person, label in people:
        lead, deal = leads.get(person, nothing), deals.get(person, nothing)
        # The pool has no calls or tasks of its own.
        done = work.get(person, nothing) if person is not None else nothing
        out.append(
            RepLine(
                owner_id=person,
                name=label,
                leads=_int(lead[0]),
                open_leads=_int(lead[1]),
                not_contacted=_int(lead[2]),
                speed_median=_round(lead[3]),
                calls=_int(done[0]),
                connected=_int(done[1]),
                tasks_due=_int(done[2]),
                on_time=_int(done[3]),
                won=_int(deal[0]),
                won_value=_rupees(deal[1]),
                lost=_int(deal[2]),
                open_value=_rupees(deal[3]),
                target=targets.get(person) if person is not None else None,
            )
        )
    return out


def whole_month(f: Filters, today: date | None = None) -> str | None:
    """The month key when the period is one calendar month, or this month so far (targets are
    monthly)."""
    if f.start.day != 1 or f.end.replace(day=1) != f.start:
        return None
    if f.end == cal.month_end(f.start) or (today is not None and f.end == today):
        return cal.month_key(f.start)
    return None


async def reps(db: AsyncSession, c: Ctx) -> list[RepLine]:
    who = await names(db)
    people = [
        (person, who.get(person, "A former member") if person is not None else "Unassigned")
        for person in await _people(db, c)
    ]
    out = await rep_lines(db, c, people, whole_month(c.f, c.today))
    return sorted(out, key=lambda r: (r.owner_id is None, -r.won_value, -r.won, -r.leads, r.name))


def team_median(lines: list[RepLine]) -> RepLine:
    """The middle of the team on each figure, with no names: what a rep compares themself with."""

    def mid(values: list[Any]) -> Any:
        values = [v for v in values if v is not None]
        return median(values) if values else None

    out = RepLine(owner_id=None, name="Team median")
    for name in (
        "leads",
        "open_leads",
        "not_contacted",
        "calls",
        "connected",
        "tasks_due",
        "on_time",
        "won",
        "lost",
    ):
        value = mid([getattr(line, name) for line in lines])
        setattr(out, name, round(value, 1) if isinstance(value, float) else value or 0)
    out.speed_median = mid([line.speed_median for line in lines])
    out.won_value = Decimal(mid([line.won_value for line in lines]) or 0).quantize(Decimal("0.01"))
    out.open_value = Decimal(mid([line.open_value for line in lines]) or 0).quantize(
        Decimal("0.01")
    )
    return out


# ── Losses ──
@dataclass
class LossLine:
    category: str
    label: str
    deals: int
    leads: int
    value: Decimal
    stage: str | None  # the stage most of these deals were at when lost


def _category(column: Any) -> Any:
    return case((column.in_(tuple(LOST_LABELS)), column), else_="other")


def loss_deal_ids(c: Ctx, category: str | None = None) -> IdSet:
    ids = deals_lost_ids(c)
    return ids.where(_category(Deal.lost_category) == category) if category else ids


def loss_lead_ids(c: Ctx, category: str | None = None) -> IdSet:
    ids = leads_dropped_ids(c)
    return ids.where(_category(Lead.lost_category) == category) if category else ids


async def losses(db: AsyncSession, c: Ctx, st: Stages | None = None) -> list[LossLine]:
    st = st or await stages(db, c.tenant_id)
    deal_cat = _category(Deal.lost_category)
    deal_rows = {
        str(cat): (int(n), Decimal(v))
        for cat, n, v in (
            await db.execute(
                select(deal_cat, func.count(Deal.id), func.coalesce(func.sum(credited(c)), 0))
                .where(Deal.tenant_id == c.tenant_id, Deal.id.in_(deals_lost_ids(c)))
                .group_by(deal_cat)
            )
        ).all()
    }
    lead_cat = _category(Lead.lost_category)
    lead_rows = {
        str(cat): int(n)
        for cat, n in (
            await db.execute(
                select(lead_cat, func.count(Lead.id))
                .where(Lead.tenant_id == c.tenant_id, Lead.id.in_(leads_dropped_ids(c)))
                .group_by(lead_cat)
            )
        ).all()
    }
    # The stage before "lost", from each lost deal's last change to lost.
    last = (
        select(
            DealHistory.deal_id,
            DealHistory.old_value,
            func.row_number()
            .over(partition_by=DealHistory.deal_id, order_by=DealHistory.changed_at.desc())
            .label("n"),
        )
        .where(
            DealHistory.tenant_id == c.tenant_id,
            DealHistory.field == "stage",
            DealHistory.new_value == "lost",
            DealHistory.deal_id.in_(deals_lost_ids(c)),
        )
        .subquery()
    )
    stage_rows = (
        await db.execute(
            select(deal_cat, last.c.old_value, func.count())
            .select_from(Deal.__table__.join(last, last.c.deal_id == Deal.id))
            .where(Deal.tenant_id == c.tenant_id, last.c.n == 1)
            .group_by(deal_cat, last.c.old_value)
            .order_by(func.count().desc())
        )
    ).all()
    top_stage: dict[str, str] = {}
    for cat, stage, _n in stage_rows:
        if stage:
            top_stage.setdefault(str(cat), st.labels.get(str(stage), str(stage)))
    out = [
        LossLine(
            category=cat,
            label=LOST_LABELS[cat],
            deals=deal_rows.get(cat, (0, Decimal(0)))[0],
            leads=lead_rows.get(cat, 0),
            value=deal_rows.get(cat, (0, Decimal(0)))[1].quantize(Decimal("0.01")),
            stage=top_stage.get(cat),
        )
        for cat in deal_rows.keys() | lead_rows.keys()
    ]
    return sorted(out, key=lambda r: (-(r.deals + r.leads), -r.value, r.category))


# ── Response: speed to lead and chats ──
@dataclass
class Response:
    leads_in: int
    touched: int
    contacted_fast: int
    not_contacted: int
    speed_median: float | None
    speed_p90: float | None
    first_waits: int
    frt_median: float | None
    frt_p90: float | None
    waits: int
    replied: int
    reply_median: float | None
    reply_p90: float | None
    sla_measured: int
    sla_met: int
    missed: int
    auto_replied: int
    waiting_now: int
    oldest_wait_minutes: float | None


async def response(db: AsyncSession, c: Ctx) -> Response:
    w = ChatWait.c
    speed = await _percentiles(
        db,
        _minutes(FIRST_TOUCH, Lead.created_at),
        Lead.id,
        leads_in_ids(c).where(FIRST_TOUCH.is_not(None)),
        Lead.tenant_id == c.tenant_id,
    )
    reply = _minutes(w.answered_at, w.started_at)
    frt = await _percentiles(db, reply, w.id, frt_ids(c), w.tenant_id == c.tenant_id)
    every = await _percentiles(db, reply, w.id, replied_ids(c), w.tenant_id == c.tenant_id)
    oldest = await db.scalar(select(func.min(w.started_at)).where(w.id.in_(waiting_now_ids(c))))
    return Response(
        leads_in=await _count(db, leads_in_ids(c)),
        touched=await _count(db, leads_in_ids(c).where(FIRST_TOUCH.is_not(None))),
        contacted_fast=await _count(db, contacted_fast_ids(c)),
        not_contacted=await _count(db, not_contacted_ids(c)),
        speed_median=speed[0],
        speed_p90=speed[1],
        first_waits=await _count(db, waits_ids(c, w.kind == "first")),
        frt_median=frt[0],
        frt_p90=frt[1],
        waits=await _count(db, waits_ids(c)),
        replied=await _count(db, replied_ids(c)),
        reply_median=every[0],
        reply_p90=every[1],
        sla_measured=await _count(db, sla_measured_ids(c)),
        sla_met=await _count(db, sla_met_ids(c)),
        missed=await _count(db, missed_ids(c)),
        auto_replied=await _count(db, auto_replied_ids(c)),
        waiting_now=await _count(db, waiting_now_ids(c)),
        oldest_wait_minutes=round((c.now - oldest).total_seconds() / 60, 1) if oldest else None,
    )


@dataclass
class AgentLine:
    user_id: int | None
    name: str
    waits: int
    replied: int
    frt_median: float | None
    reply_median: float | None
    sla_measured: int
    sla_met: int
    missed: int
    waiting_now: int


async def agents(db: AsyncSession, c: Ctx) -> list[AgentLine]:
    w = ChatWait.c
    people = (
        (
            await db.execute(
                select(wait_person())
                .where(w.id.in_(waits_ids(c).union(waiting_now_ids(c))))
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    who = await names(db)
    reply = _minutes(w.answered_at, w.started_at)
    out = []
    for person in people:
        p = person_ctx(c, int(person) if person is not None else None)
        if person is None and not c.pool:
            continue
        frt = await _percentiles(db, reply, w.id, frt_ids(p), w.tenant_id == c.tenant_id)
        every = await _percentiles(db, reply, w.id, replied_ids(p), w.tenant_id == c.tenant_id)
        out.append(
            AgentLine(
                user_id=int(person) if person is not None else None,
                name=who.get(int(person), "A former member") if person is not None else "Nobody",
                waits=await _count(db, waits_ids(p)),
                replied=await _count(db, replied_ids(p)),
                frt_median=frt[0],
                reply_median=every[0],
                sla_measured=await _count(db, sla_measured_ids(p)),
                sla_met=await _count(db, sla_met_ids(p)),
                missed=await _count(db, missed_ids(p)),
                waiting_now=await _count(db, waiting_now_ids(p)),
            )
        )
    return sorted(out, key=lambda a: (a.user_id is None, -a.waits, a.name))


async def heatmap(db: AsyncSession, c: Ctx) -> list[tuple[int, int, int, float | None]]:
    """(weekday 0 = Monday, hour, waits answered, median reply minutes) by when the wait began."""
    w = ChatWait.c
    local = func.timezone(c.clock.timezone, w.started_at)
    dow = (extract("isodow", local) - 1).label("dow")
    hour = extract("hour", local).label("hour")
    reply = _minutes(w.answered_at, w.started_at)
    rows = (
        await db.execute(
            select(dow, hour, func.count(), func.percentile_cont(0.5).within_group(reply))
            .where(w.id.in_(replied_ids(c)))
            .group_by(dow, hour)
        )
    ).all()
    return [
        (int(d), int(h), int(n), round(float(m), 1) if m is not None else None)
        for d, h, n, m in rows
    ]


# ── Trend ──
Bucket = Literal["day", "week", "month"]
TREND_METRICS = (
    "leads",
    "contacted_fast",
    "won_deals",
    "won_value",
    "win_rate",
    "avg_deal",
    "cycle",
)
# Ratios and medians have no value in a bucket with nothing to divide: None, never zero.
RATIO_METRICS = ("contacted_fast", "win_rate", "avg_deal", "cycle")


def _buckets(start: date, end: date, bucket: Bucket) -> list[date]:
    if bucket == "day":
        return [start + timedelta(days=i) for i in range((end - start).days + 1)]
    if bucket == "week":
        first = start - timedelta(days=start.weekday())
        return [first + timedelta(weeks=i) for i in range((end - first).days // 7 + 1)]
    out, cursor = [], start.replace(day=1)
    while cursor <= end:
        out.append(cursor)
        cursor = date(cursor.year + cursor.month // 12, cursor.month % 12 + 1, 1)
    return out


async def trend(
    db: AsyncSession, c: Ctx, metric: str, bucket: Bucket
) -> list[tuple[date, Decimal | None]]:
    """The metric per bucket over the period, every bucket present. Counts and sums are zero
    when nothing happened; a share, an average or a median is None when there was nothing to
    measure."""
    if metric not in TREND_METRICS:
        raise ApiError("not_found", "Unknown trend.", 404)
    tz = c.clock.timezone

    async def by(query: Any) -> dict[date, Decimal]:
        return {
            row[0].date(): Decimal(row[1])
            for row in (await db.execute(query)).all()
            if row[1] is not None
        }

    def leads(ids: IdSet) -> Any:
        key = func.date_trunc(bucket, func.timezone(tz, Lead.created_at))
        return (
            select(key, func.count(Lead.id))
            .where(Lead.id.in_(ids), Lead.tenant_id == c.tenant_id)
            .group_by(key)
        )

    def deals(ids: IdSet, at: Any, measure: Any) -> Any:
        key = func.date_trunc(bucket, func.timezone(tz, at))
        return (
            select(key, measure)
            .select_from(_deals_from())
            .where(Deal.id.in_(ids), Deal.tenant_id == c.tenant_id)
            .group_by(key)
        )

    won = deals_won_ids(c)
    buckets = _buckets(c.f.start, c.f.end, bucket)
    if metric == "leads":
        found = await by(leads(leads_in_ids(c)))
        return [(b, found.get(b, Decimal(0))) for b in buckets]
    if metric == "won_deals":
        found = await by(deals(won, Deal.won_at, func.count(Deal.id)))
        return [(b, found.get(b, Decimal(0))) for b in buckets]
    if metric == "won_value":
        found = await by(deals(won, Deal.won_at, func.sum(credited(c))))
        return [(b, found.get(b, Decimal(0))) for b in buckets]
    if metric == "cycle":
        days_ = extract("epoch", Deal.won_at - Lead.created_at) / 86400
        found = await by(deals(won, Deal.won_at, func.percentile_cont(0.5).within_group(days_)))
        return [(b, round(found[b], 1) if b in found else None) for b in buckets]

    def share(part: dict[date, Decimal], whole: dict[date, Decimal]) -> list[Any]:
        return [
            (b, round(part.get(b, Decimal(0)) * 100 / whole[b], 1) if whole.get(b) else None)
            for b in buckets
        ]

    if metric == "contacted_fast":
        return share(await by(leads(contacted_fast_ids(c))), await by(leads(leads_in_ids(c))))
    wins = await by(deals(won, Deal.won_at, func.count(Deal.id)))
    if metric == "win_rate":
        losses_ = await by(deals(deals_lost_ids(c), Deal.lost_at, func.count(Deal.id)))
        closed = {b: wins.get(b, Decimal(0)) + losses_.get(b, Decimal(0)) for b in buckets}
        return share(wins, closed)
    value = await by(deals(won, Deal.won_at, func.sum(credited(c))))
    return [
        (b, (value.get(b, Decimal(0)) / wins[b]).quantize(Decimal("0.01")) if wins.get(b) else None)
        for b in buckets
    ]


# ── This month: target and what is closing ──
# The day of the month from which this month's pace is projected to its end.
PACE_FROM_DAY = 7


@dataclass
class Target:
    month_start: date
    month_end: date
    today: date
    won: Decimal
    won_deals: int
    target: Decimal | None
    target_of: str  # "person", "people", "workspace", "company" or "" when none is set
    days_total: int
    days_gone: int
    # None in the month's first days: one early deal is no pace to project (PACE_FROM_DAY).
    on_track: Decimal | None
    needed_per_day: Decimal | None
    closing_deals: int
    closing_value: Decimal
    closing_weighted: Decimal


def closing_ids(c: Ctx, month_end: date) -> IdSet:
    return open_deal_ids(c).where(
        Deal.expected_close_at >= c.today, Deal.expected_close_at <= month_end
    )


async def _goal(db: AsyncSession, c: Ctx, month: str) -> tuple[Decimal | None, str]:
    """The month's target for the people and workspace in view, by the rule Forecast uses."""
    from janus_api.crm.forecasting import month_target

    return await month_target(db, c.tenant_id, month, c.owners, c.scope.crm_ids)


async def target(db: AsyncSession, c: Ctx, st: Stages | None = None) -> Target:
    """This calendar month so far, for the people and workspace the filters cover."""
    st = st or await stages(db, c.tenant_id)
    start = c.today.replace(day=1)
    end = cal.month_end(start)
    m = c.at(replace(c.f, start=start, end=c.today))
    won = deals_won_ids(m)
    won_value = await _won_value(db, m, won)
    goal, of = await _goal(db, m, cal.month_key(start))
    days_total, days_gone = (end - start).days + 1, (c.today - start).days + 1
    on_track = (
        (won_value / days_gone * days_total).quantize(Decimal("0.01"))
        if days_gone >= PACE_FROM_DAY
        else None
    )
    left = days_total - days_gone + 1  # today still counts
    needed = (
        (max(goal - won_value, Decimal(0)) / left).quantize(Decimal("0.01"))
        if goal is not None
        else None
    )
    rows = (
        await db.execute(
            select(Deal.crm_id, Deal.stage, func.count(Deal.id), func.sum(credited(m)))
            .where(Deal.tenant_id == c.tenant_id, Deal.id.in_(closing_ids(m, end)))
            .group_by(Deal.crm_id, Deal.stage)
        )
    ).all()
    closing, value, weighted = 0, Decimal(0), Decimal(0)
    for crm_id, stage, n, amount_ in rows:
        closing += int(n)
        value += Decimal(amount_ or 0)
        probs = st.probability.get(crm_id, st.probability[None])
        weighted += Decimal(amount_ or 0) * probs.get(str(stage), Decimal(0))
    return Target(
        month_start=start,
        month_end=end,
        today=c.today,
        won=won_value,
        won_deals=await _count(db, won),
        target=goal,
        target_of=of,
        days_total=days_total,
        days_gone=days_gone,
        on_track=on_track,
        needed_per_day=needed,
        closing_deals=closing,
        closing_value=value.quantize(Decimal("0.01")),
        closing_weighted=weighted.quantize(Decimal("0.01")),
    )


# ── Drill-down ──
Kind = Literal["lead", "deal", "activity", "chat"]


def drill_set(c: Ctx, metric: str, bucket: str | None, st: Stages) -> tuple[Kind, IdSet]:
    """The records behind one figure: the same set its number counts."""
    simple: dict[str, tuple[Kind, Callable[[Ctx], IdSet]]] = {
        "leads_in": ("lead", leads_in_ids),
        "contacted_fast": ("lead", contacted_fast_ids),
        "not_contacted": ("lead", not_contacted_ids),
        "contacted_unlogged": ("lead", lambda x: contacted_unlogged_ids(x, st)),
        "leads_dropped": ("lead", leads_dropped_ids),
        "overdue_followups": ("lead", overdue_followup_ids),
        "deals_won": ("deal", deals_won_ids),
        "won_value": ("deal", deals_won_ids),
        "deals_lost": ("deal", deals_lost_ids),
        "open_pipeline": ("deal", open_deal_ids),
        "slipped": ("deal", slipped_ids),
        "undated": ("deal", undated_ids),
        "closing": ("deal", lambda x: closing_ids(x, cal.month_end(x.today.replace(day=1)))),
        "overdue_activities": ("activity", overdue_activity_ids),
        "calls": ("activity", calls_ids),
        "connected": ("activity", connected_ids),
        "tasks_due": ("activity", tasks_due_ids),
        "on_time": ("activity", on_time_ids),
        "waits": ("chat", lambda x: waits_ids(x)),
        "first_waits": ("chat", lambda x: waits_ids(x, ChatWait.c.kind == "first")),
        "frt": ("chat", frt_ids),
        "replied": ("chat", replied_ids),
        "missed": ("chat", missed_ids),
        "auto_replied": ("chat", auto_replied_ids),
        "sla_measured": ("chat", sla_measured_ids),
        "sla_met": ("chat", sla_met_ids),
        "waiting_now": ("chat", waiting_now_ids),
    }
    if metric in simple:
        simple_kind, build = simple[metric]
        return simple_kind, build(c)
    if metric == "funnel" and bucket:
        return "lead", funnel_ids(c, bucket, st)
    if metric == "stage" and bucket:
        return "deal", stage_ids(c, bucket)
    if metric == "loss_deals":
        return "deal", loss_deal_ids(c, bucket)
    if metric == "loss_leads":
        return "lead", loss_lead_ids(c, bucket)
    if metric.startswith("source_") and bucket:
        measure = metric.removeprefix("source_")
        source_kind: Kind = "deal" if measure == "revenue" else "lead"
        return source_kind, source_ids(c, bucket, measure, st)
    if metric.startswith("rep_") and bucket is not None:
        measure = metric.removeprefix("rep_")
        if measure not in REP_MEASURES:
            raise ApiError("not_found", "Unknown figure.", 404)
        if bucket != "unassigned" and not bucket.isdigit():
            raise ApiError("not_found", "Unknown person.", 404)
        person = None if bucket == "unassigned" else int(bucket)
        if person is not None and c.owners is not None and person not in c.owners:
            raise ApiError("forbidden", "You can only see figures for your own team.", 403)
        if person is None and not c.pool:
            raise ApiError("forbidden", "Only people who hand out leads see the pool.", 403)
        p = person_ctx(c, person)
        built = REP_MEASURES[measure](p)
        rep_kind: Kind = (
            "deal"
            if measure in ("won", "lost", "open_deals")
            else "activity"
            if measure in ("calls", "connected", "tasks_due", "on_time")
            else "lead"
        )
        return rep_kind, built
    raise ApiError("not_found", "Unknown figure.", 404)


@dataclass
class DrillRow:
    id: int
    kind: Kind
    title: str
    detail: str
    owner: str | None
    at: datetime | None
    stage: str | None = None
    amount: str | None = None
    minutes: float | None = None
    href: str = ""


async def drill_rows(
    db: AsyncSession, c: Ctx, kind: Kind, ids: IdSet, after_id: int, limit: int, st: Stages
) -> list[DrillRow]:
    from janus_api.crm.schemas import _SOURCE_LABELS

    who = await names(db)

    def person(value: int | None) -> str | None:
        return who.get(int(value), "A former member") if value else None

    if kind == "lead":
        rows = (
            await db.execute(
                select(
                    Lead.id,
                    Contact.name,
                    Contact.company,
                    Lead.source,
                    Lead.stage,
                    Lead.owner_id,
                    Lead.created_at,
                    _minutes(FIRST_TOUCH, Lead.created_at),
                )
                .join(
                    Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id)
                )
                .where(Lead.tenant_id == c.tenant_id, Lead.id.in_(ids), Lead.id > after_id)
                .order_by(Lead.id)
                .limit(limit)
            )
        ).all()
        return [
            DrillRow(
                id=r[0],
                kind="lead",
                title=r[1] or "Unnamed lead",
                detail=" · ".join(filter(None, [r[2], _SOURCE_LABELS.get(str(r[3]), str(r[3]))])),
                owner=person(r[5]),
                at=r[6],
                stage=str(r[4]),
                minutes=round(float(r[7]), 1) if r[7] is not None else None,
                href=f"/leads/{r[0]}",
            )
            for r in rows
        ]
    if kind == "deal":
        rows = (
            await db.execute(
                select(
                    Deal.id,
                    Deal.name,
                    Contact.name,
                    Deal.stage,
                    _credited_person(Deal, Lead),
                    Deal.won_at,
                    Deal.lost_at,
                    Deal.created_at,
                    credited(c),
                    Deal.lost_reason,
                    Deal.lost_category,
                )
                .select_from(
                    _deals_from().join(
                        Contact.__table__,
                        (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id),
                    )
                )
                .where(Deal.tenant_id == c.tenant_id, Deal.id.in_(ids), Deal.id > after_id)
                .order_by(Deal.id)
                .limit(limit)
            )
        ).all()
        out = []
        for r in rows:
            detail = r[2] or ""
            if r[3] == "lost":
                reason = LOST_LABELS.get(str(r[10]), "Other")
                detail = " · ".join(filter(None, [detail, reason, (r[9] or "")[:120]]))
            out.append(
                DrillRow(
                    id=r[0],
                    kind="deal",
                    title=r[1],
                    detail=detail,
                    owner=person(r[4]),
                    at=r[5] or r[6] or r[7],
                    stage=st.labels.get(str(r[3]), str(r[3])),
                    amount=money(r[8]),
                    href=f"/deals/{r[0]}",
                )
            )
        return out
    if kind == "activity":
        rows = (
            await db.execute(
                select(
                    Activity.id,
                    Activity.kind,
                    Activity.subject,
                    Activity.assigned_to,
                    Activity.due_at,
                    Activity.completed_at,
                    Activity.outcome,
                    Activity.lead_id,
                )
                .where(
                    Activity.tenant_id == c.tenant_id, Activity.id.in_(ids), Activity.id > after_id
                )
                .order_by(Activity.id)
                .limit(limit)
            )
        ).all()
        return [
            DrillRow(
                id=r[0],
                kind="activity",
                title=r[2] or str(r[1]).title(),
                detail=" · ".join(
                    filter(None, [str(r[1]).title(), (r[6] or "").replace("_", " ")])
                ),
                owner=person(r[3]),
                at=r[5] or r[4],
                stage="Done" if r[5] else "Open",
                href=f"/leads/{r[7]}" if r[7] else "/activities",
            )
            for r in rows
        ]
    w = ChatWait.c
    conv = Conversations.c
    rows = (
        await db.execute(
            select(
                w.id,
                w.conversation_id,
                Contact.name,
                w.channel,
                wait_person(),
                w.started_at,
                w.answered_at,
                _minutes(func.coalesce(w.answered_at, func.now()), w.started_at),
                w.closed_unanswered_at,
                w.kind,
            )
            .select_from(
                ChatWait.join(Conversations, conv.id == w.conversation_id).join(
                    Contact.__table__,
                    (Contact.id == conv.contact_id) & (Contact.tenant_id == conv.tenant_id),
                )
            )
            .where(w.tenant_id == c.tenant_id, w.id.in_(ids), w.id > after_id)
            .order_by(w.id)
            .limit(limit)
        )
    ).all()
    return [
        DrillRow(
            id=r[0],
            kind="chat",
            title=r[2] or "Customer",
            detail=" · ".join(
                [
                    "Email" if r[3] == "email" else "WhatsApp",
                    "first message" if r[9] == "first" else "later message",
                    "answered" if r[6] else ("closed unanswered" if r[8] else "waiting"),
                ]
            ),
            owner=person(r[4]),
            at=r[5],
            minutes=round(float(r[7]), 1) if r[7] is not None else None,
            href=f"/inbox?c={r[1]}",
        )
        for r in rows
    ]


async def drill(
    db: AsyncSession, c: Ctx, metric: str, bucket: str | None, after_id: int, limit: int
) -> tuple[Kind, int, list[DrillRow]]:
    st = await stages(db, c.tenant_id)
    kind, ids = drill_set(c, metric, bucket, st)
    total = await _count(db, ids)
    return kind, total, await drill_rows(db, c, kind, ids, after_id, limit, st)


# ── What changed: plain sentences from the figures above ──
@dataclass
class Highlight:
    tone: Literal["good", "bad", "info"]
    text: str
    metric: str | None  # the drill-down that lists its records
    bucket: str | None = None
    weight: int = 0  # higher comes first within its tone


def rupees(value: Decimal) -> str:
    """₹ the Indian way, short: ₹8,500 · ₹3.40 L · ₹1.25 Cr."""
    n = Decimal(value or 0)
    if abs(n) >= 10_000_000:
        return f"₹{n / 10_000_000:.2f} Cr"
    if abs(n) >= 100_000:
        return f"₹{n / 100_000:.2f} L"
    whole = f"{int(n.quantize(Decimal(1))):d}"
    sign, digits = ("-", whole[1:]) if whole.startswith("-") else ("", whole)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        digits = ",".join(([head] if head else []) + groups + [tail])
    return f"{sign}₹{digits}"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _moved(now: Decimal, before: Decimal) -> int | None:
    """Whole-percent change, or None when there is no base to compare with."""
    if before == 0:
        return None
    return int(((now - before) * 100 / before).to_integral_value())


async def _by_source(db: AsyncSession, c: Ctx) -> dict[str, int]:
    rows = (
        await db.execute(
            select(Lead.source, func.count(Lead.id))
            .where(Lead.id.in_(leads_in_ids(c)), Lead.tenant_id == c.tenant_id)
            .group_by(Lead.source)
        )
    ).all()
    return {str(source): int(n) for source, n in rows}


async def highlights(
    db: AsyncSession, c: Ctx, before: Ctx | None, source_label: Callable[[str], str]
) -> list[Highlight]:
    """At most five things worth a manager's attention in this period, worst news first. Each
    is worked out from the same figures and records the page shows; nothing is guessed."""
    st = await stages(db, c.tenant_id)
    now = await period_summary(db, c, st)
    was = await period_summary(db, before, st) if before else None
    out: list[Highlight] = []

    # Leads coming in, and which source moved them.
    if was is not None and max(now.leads_in, was.leads_in) >= 5:
        moved = _moved(Decimal(now.leads_in), Decimal(was.leads_in))
        if moved is not None and abs(moved) >= 20:
            text = (
                f"New leads {'up' if moved > 0 else 'down'} {abs(moved)}% on the period before "
                f"({now.leads_in} against {was.leads_in})"
            )
            assert before is not None
            here, there = await _by_source(db, c), await _by_source(db, before)
            diffs = {k: here.get(k, 0) - there.get(k, 0) for k in set(here) | set(there)}
            total = now.leads_in - was.leads_in
            top = max(diffs, key=lambda k: diffs[k] * (1 if total > 0 else -1), default=None)
            if top is not None and total and diffs[top] * total > 0 and diffs[top] / total >= 0.5:
                text += f", mostly {source_label(top)} ({diffs[top]:+d})"
            out.append(Highlight("good" if moved > 0 else "bad", text + ".", "leads_in", None, 3))

    # Money won.
    if was is not None and was.won_value > 0:
        moved = _moved(now.won_value, was.won_value)
        if moved is not None and abs(moved) >= 20:
            out.append(
                Highlight(
                    "good" if moved > 0 else "bad",
                    f"Won value {'up' if moved > 0 else 'down'} {abs(moved)}%: "
                    f"{rupees(now.won_value)} against {rupees(was.won_value)}.",
                    "won_value",
                    None,
                    4,
                )
            )

    # Win rate, when enough deals closed in both periods to mean something.
    if was is not None:
        closed_now, closed_was = now.deals_won + now.deals_lost, was.deals_won + was.deals_lost
        if closed_now >= 4 and closed_was >= 4:
            rate_now = now.deals_won * 100 / closed_now
            rate_was = was.deals_won * 100 / closed_was
            if abs(rate_now - rate_was) >= 10:
                out.append(
                    Highlight(
                        "good" if rate_now > rate_was else "bad",
                        f"Win rate {round(rate_now)}%, from {round(rate_was)}% in the period "
                        f"before ({now.deals_won} won, {now.deals_lost} lost).",
                        "deals_lost",
                        None,
                        3,
                    )
                )

    # Leads still waiting for anyone.
    stale = await _count(
        db, not_contacted_ids(c).where(Lead.created_at < c.now - timedelta(hours=24))
    )
    if stale:
        out.append(
            Highlight(
                "bad",
                f"{_plural(stale, 'new lead')} {'has' if stale == 1 else 'have'} waited over a "
                "day without any contact.",
                "not_contacted",
                None,
                9,
            )
        )

    # Chats waiting right now.
    waiting = await _count(db, waiting_now_ids(c))
    if waiting:
        out.append(
            Highlight(
                "bad",
                f"{_plural(waiting, 'customer')} {'is' if waiting == 1 else 'are'} waiting for a "
                "reply on chat right now.",
                "waiting_now",
                None,
                8,
            )
        )

    # Deals past their close date.
    slipped = slipped_ids(c)
    slipped_n = await _count(db, slipped)
    if slipped_n:
        value = await _won_value(db, c, slipped)
        out.append(
            Highlight(
                "bad",
                f"{_plural(slipped_n, 'open deal')} worth {rupees(value)} "
                f"{'is' if slipped_n == 1 else 'are'} past {'its' if slipped_n == 1 else 'their'}"
                " expected close date.",
                "slipped",
                None,
                7,
            )
        )

    # Follow-ups nobody did.
    overdue = await _count(db, overdue_followup_ids(c))
    if overdue:
        out.append(
            Highlight(
                "bad",
                f"{_plural(overdue, 'follow-up')} on open leads {'is' if overdue == 1 else 'are'} "
                "overdue.",
                "overdue_followups",
                None,
                6,
            )
        )

    # Where the funnel loses most people.
    steps = await funnel(db, c, st)
    # Up to Proposal only: a recent period's proposals have not had time to be won yet.
    keys = [k for k, _ in FUNNEL_STEPS if k != "won"]
    labels = dict(FUNNEL_STEPS)
    worst: tuple[float, str, str] | None = None
    for prev, step in zip(keys, keys[1:], strict=False):
        if steps[prev] >= 5:
            rate = steps[step] / steps[prev]
            if worst is None or rate < worst[0]:
                worst = (rate, prev, step)
    if worst is not None and worst[0] < 0.6:
        rate, prev, step = worst
        out.append(
            Highlight(
                "info",
                f"Biggest drop in the funnel: {labels[prev]} to {labels[step]}. "
                f"{round(rate * 100)}% move on ({steps[step]} of {steps[prev]}).",
                "funnel",
                prev,
                5,
            )
        )

    # Contacts that happened but were never logged.
    contacted = steps["contacted"]
    unlogged = now.contacted_unlogged
    if unlogged >= 3 and unlogged * 4 >= contacted:
        out.append(
            Highlight(
                "info",
                f"{_plural(unlogged, 'lead')} {'was' if unlogged == 1 else 'were'} marked "
                "contacted with no call, chat or email logged, so speed to lead leaves "
                f"{'it' if unlogged == 1 else 'them'} out.",
                "contacted_unlogged",
                None,
                4,
            )
        )

    # Deals at a stage the pipeline no longer has.
    lines, _, _ = await pipeline(db, c)
    for line in lines:
        if not line.in_pipeline:
            out.append(
                Highlight(
                    "info",
                    f"{_plural(line.deals, 'deal')} ({rupees(line.value)}) "
                    f"{'is' if line.deals == 1 else 'are'} at “{line.label}”, a stage the pipeline"
                    " does not have, so the weighted pipeline counts "
                    f"{'it' if line.deals == 1 else 'them'} as zero.",
                    "stage",
                    line.stage,
                    3,
                )
            )

    order = {"bad": 0, "good": 1, "info": 2}
    out.sort(key=lambda h: (order[h.tone], -h.weight))
    return out[:5]
