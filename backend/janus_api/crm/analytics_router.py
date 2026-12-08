"""Sales Analytics API: /v1/crm/analytics/*.

Open to everyone with CRM access (leads:read_own). What each person sees follows their CrmScope:
a rep their own records, a manager their team's, the owner everyone's. Every route takes the same
filters, so a page, its drill-down and a shared link always cover the same records.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from janus_api.auth.service import Actor
from janus_api.core import calendar as cal
from janus_api.core.deps import Db, require
from janus_api.core.errors import ApiError
from janus_api.core.reports import Report
from janus_api.crm import analytics as engine
from janus_api.crm.ai_actions import ActionOut
from janus_api.crm.crm_access import crm_scope
from janus_api.crm.field_security import FieldSecureRoute, current, scrub_text
from janus_api.crm.models import Lead
from janus_api.crm.schemas import _SOURCE_LABELS
from janus_api.org.overview import company_calendar

router = APIRouter(prefix="/v1/crm/analytics", tags=["CRM analytics"], route_class=FieldSecureRoute)
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
CHANNELS = ("whatsapp", "email")


def source_label(source: str) -> str:
    return _SOURCE_LABELS.get(source, source.replace("_", " ").title())


def _ids(raw: str | None) -> tuple[tuple[int, ...] | None, bool]:
    if not raw:
        return None, False
    people, pool = [], False
    for part in raw.split(","):
        part = part.strip()
        if part == "unassigned":
            pool = True
        elif part.isdigit():
            people.append(int(part))
        elif part:
            raise ApiError("invalid_owner", "Choose people from the list.", 422)
    return (tuple(dict.fromkeys(people)) or None), pool


def _words(raw: str | None, allowed: tuple[str, ...] | None = None) -> tuple[str, ...] | None:
    if not raw:
        return None
    items = tuple(dict.fromkeys(p.strip() for p in raw.split(",") if p.strip()))
    if allowed is not None and any(i not in allowed for i in items):
        raise ApiError("invalid_filter", "Choose from the list.", 422)
    if any(len(i) > 30 for i in items):
        raise ApiError("invalid_filter", "Choose from the list.", 422)
    return items or None


async def _context(
    actor: Actor,
    db: Db,
    start: date | None,
    end: date | None,
    crm_id: int | None,
    owner: str | None,
    source: str | None,
    channel: str | None,
) -> engine.Ctx:
    tenant_id = actor.session.tenant_id
    scope = await crm_scope(db, tenant_id, actor.user.id, actor.permissions, crm_id)
    clock = await company_calendar(db, tenant_id)
    today = cal.today_in(clock.timezone)
    owners, pool = _ids(owner)
    f = engine.Filters(
        start=start or today.replace(day=1),
        end=end or today,
        owners=owners,
        unassigned=pool,
        sources=_words(source),
        channels=_words(channel, CHANNELS),
    )
    if f.days > 3660:
        raise ApiError("invalid_period", "Choose a period of up to ten years.", 422)
    return engine.context(scope, clock, f, may_assign=engine.may_assign(scope, actor.permissions))


async def ctx(
    actor: Reader,
    db: Db,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    crm_id: int | None = None,
    owner: Annotated[str | None, Query(max_length=400)] = None,
    source: Annotated[str | None, Query(max_length=400)] = None,
    channel: Annotated[str | None, Query(max_length=40)] = None,
) -> engine.Ctx:
    return await _context(actor, db, start, end, crm_id, owner, source, channel)


Context = Annotated[engine.Ctx, Depends(ctx)]
CompareQ = Annotated[engine.Compare, Query(alias="cmp")]


class PeriodOut(BaseModel):
    start: date
    end: date
    days: int


def _period(f: engine.Filters | None) -> PeriodOut | None:
    return PeriodOut(start=f.start, end=f.end, days=f.days) if f else None


# ── Meta ──
class Option(BaseModel):
    value: str
    label: str


class Definition(BaseModel):
    label: str
    definition: str


class MetaOut(BaseModel):
    timezone: str
    today: date
    fiscalYearStart: str
    # People the owner filter may pick; empty when the person sees only their own figures.
    people: list[Option]
    showUnassigned: bool
    sources: list[Option]
    definitions: dict[str, Definition]
    scope: Literal["own", "team", "company"]


@router.get("/meta", response_model=MetaOut)
async def meta(actor: Reader, db: Db, crm_id: int | None = None) -> MetaOut:
    tenant_id = actor.session.tenant_id
    scope = await crm_scope(db, tenant_id, actor.user.id, actor.permissions, crm_id)
    clock = await company_calendar(db, tenant_id)
    who = await engine.names(db)
    if scope.owners is None:
        ids = sorted(who, key=lambda i: who[i])
        kind: Literal["own", "team", "company"] = "company"
    else:
        ids = list(scope.owners)
        kind = "team" if len(ids) > 1 else "own"
    people = [Option(value=str(i), label=who.get(i, "A former member")) for i in ids]
    found = (
        (
            await db.execute(
                select(Lead.source)
                .where(Lead.tenant_id == tenant_id, *scope.workspace(Lead.crm_id))
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    known = sorted({str(s) for s in found} | {"manual", "website", "whatsapp", "indiamart"})
    return MetaOut(
        timezone=clock.timezone,
        today=cal.today_in(clock.timezone),
        fiscalYearStart=clock.fiscal_year_start,
        people=people if kind != "own" else [],
        showUnassigned=engine.may_assign(scope, actor.permissions),
        sources=[Option(value=s, label=source_label(s)) for s in known],
        definitions={
            k: Definition(label=v[0], definition=v[1]) for k, v in engine.DEFINITIONS.items()
        },
        scope=kind,
    )


# ── Summary ──
class PeriodFigures(BaseModel):
    leadsIn: int
    contactedFast: int
    contactedFastPct: float | None
    notContacted: int
    contactedUnlogged: int
    dealsWon: int
    wonValue: str
    dealsLost: int
    leadsDropped: int
    winRate: float | None
    avgDeal: str | None
    cycleMedianDays: float | None
    cycleMeanDays: float | None


class NowFigures(BaseModel):
    openDeals: int
    openValue: str
    weightedValue: str
    overdueActivities: int
    overdueFollowUps: int
    # Whether deals nobody owns are in the open figures (a manager who hands out leads sees them).
    unassignedIncluded: bool


class SummaryOut(BaseModel):
    period: PeriodOut
    previous: PeriodOut | None
    current: PeriodFigures
    before: PeriodFigures | None
    now: NowFigures


def _figures(s: engine.Summary) -> PeriodFigures:
    closed = s.deals_won + s.deals_lost
    return PeriodFigures(
        leadsIn=s.leads_in,
        contactedFast=s.contacted_fast,
        contactedFastPct=engine.pct(s.contacted_fast, s.leads_in),
        notContacted=s.not_contacted,
        contactedUnlogged=s.contacted_unlogged,
        dealsWon=s.deals_won,
        wonValue=engine.money(s.won_value),
        dealsLost=s.deals_lost,
        leadsDropped=s.leads_dropped,
        winRate=engine.pct(s.deals_won, closed),
        avgDeal=engine.money(s.won_value / s.deals_won) if s.deals_won else None,
        cycleMedianDays=s.cycle_median,
        cycleMeanDays=s.cycle_mean,
    )


@router.get("/summary", response_model=SummaryOut)
async def summary(c: Context, db: Db, compare: CompareQ = "previous") -> SummaryOut:
    before_f = c.f.compared(compare)
    now = await engine.now_summary(db, c)
    return SummaryOut(
        period=PeriodOut(start=c.f.start, end=c.f.end, days=c.f.days),
        previous=_period(before_f),
        current=_figures(await engine.period_summary(db, c)),
        before=_figures(await engine.period_summary(db, c.at(before_f))) if before_f else None,
        now=NowFigures(
            openDeals=now.open_deals,
            openValue=engine.money(now.open_value),
            weightedValue=engine.money(now.weighted),
            overdueActivities=now.overdue_activities,
            overdueFollowUps=now.overdue_followups,
            unassignedIncluded=c.pool,
        ),
    )


# ── Funnel ──
class FunnelStep(BaseModel):
    key: str
    label: str
    count: int
    previous: int | None
    pctOfLeads: float | None
    pctOfPrevious: float | None


class FunnelOut(BaseModel):
    period: PeriodOut
    previous: PeriodOut | None
    steps: list[FunnelStep]
    lost: int
    lostPrevious: int | None


@router.get("/funnel", response_model=FunnelOut)
async def funnel(c: Context, db: Db, compare: CompareQ = "previous") -> FunnelOut:
    st = await engine.stages(db, c.tenant_id)
    now = await engine.funnel(db, c, st)
    before_f = c.f.compared(compare)
    before = await engine.funnel(db, c.at(before_f), st) if before_f else None
    steps, prior = [], None
    for key, label in engine.FUNNEL_STEPS:
        steps.append(
            FunnelStep(
                key=key,
                label=label,
                count=now[key],
                previous=before[key] if before else None,
                pctOfLeads=engine.pct(now[key], now["leads"]),
                pctOfPrevious=engine.pct(now[key], prior) if prior is not None else None,
            )
        )
        prior = now[key]
    return FunnelOut(
        period=PeriodOut(start=c.f.start, end=c.f.end, days=c.f.days),
        previous=_period(before_f),
        steps=steps,
        lost=now["lost"],
        lostPrevious=before["lost"] if before else None,
    )


# ── Pipeline ──
class StageOut(BaseModel):
    stage: str
    label: str
    deals: int
    value: str
    weighted: str
    inPipeline: bool


class PipelineOut(BaseModel):
    stages: list[StageOut]
    slipped: int
    undated: int
    unassignedIncluded: bool


@router.get("/pipeline", response_model=PipelineOut)
async def pipeline(c: Context, db: Db) -> PipelineOut:
    lines, slipped, undated = await engine.pipeline(db, c)
    return PipelineOut(
        stages=[
            StageOut(
                stage=s.stage,
                label=s.label,
                deals=s.deals,
                value=engine.money(s.value),
                weighted=engine.money(s.weighted),
                inPipeline=s.in_pipeline,
            )
            for s in lines
        ],
        slipped=slipped,
        undated=undated,
        unassignedIncluded=c.pool,
    )


# ── Sources ──
class SourceOut(BaseModel):
    source: str
    label: str
    leads: int
    contactedFast: int
    contactedFastPct: float | None
    notContacted: int
    qualified: int
    qualifiedPct: float | None
    deals: int
    won: int
    wonValue: str
    winPct: float | None
    avgWon: str | None
    lost: int
    open: int
    revenue: str


@router.get("/sources", response_model=list[SourceOut])
async def sources(c: Context, db: Db) -> list[SourceOut]:
    lines = await engine.sources(db, c)
    if "amount" in current().hidden:
        # Ties are broken by revenue otherwise; with deal value hidden, by name.
        lines = sorted(lines, key=lambda s: (-s.leads, s.source))
    return [
        SourceOut(
            source=s.source,
            label=source_label(s.source),
            leads=s.leads,
            contactedFast=s.contacted_fast,
            contactedFastPct=engine.pct(s.contacted_fast, s.leads),
            notContacted=s.not_contacted,
            qualified=s.qualified,
            qualifiedPct=engine.pct(s.qualified, s.leads),
            deals=s.deals,
            won=s.won,
            wonValue=engine.money(s.won_value),
            winPct=engine.pct(s.won, s.leads),
            avgWon=engine.money(s.won_value / s.won) if s.won else None,
            lost=s.lost,
            open=s.open,
            revenue=engine.money(s.revenue),
        )
        for s in lines
    ]


# ── Reps ──
class RepOut(BaseModel):
    ownerId: str | None
    name: str
    kind: Literal["person", "unassigned", "median"]
    leads: float
    openLeads: float
    notContacted: float
    speedMedianMinutes: float | None
    calls: float
    connected: float
    connectedPct: float | None
    tasksDue: float
    onTime: float
    onTimePct: float | None
    won: float
    wonValue: str
    lost: float
    winRate: float | None
    openValue: str
    target: str | None
    attainmentPct: float | None


class RepsOut(BaseModel):
    rows: list[RepOut]
    # True when only the asker's own row is shown, with the team median beside it.
    ownOnly: bool
    targetsShown: bool


def _rep(line: engine.RepLine, kind: Literal["person", "unassigned", "median"]) -> RepOut:
    closed = line.won + line.lost
    return RepOut(
        ownerId=str(line.owner_id) if line.owner_id is not None else None,
        name=line.name,
        kind=kind,
        leads=line.leads,
        openLeads=line.open_leads,
        notContacted=line.not_contacted,
        speedMedianMinutes=line.speed_median,
        calls=line.calls,
        connected=line.connected,
        connectedPct=round(line.connected * 100 / line.calls, 1) if line.calls else None,
        tasksDue=line.tasks_due,
        onTime=line.on_time,
        onTimePct=round(line.on_time * 100 / line.tasks_due, 1) if line.tasks_due else None,
        won=line.won,
        wonValue=engine.money(line.won_value),
        lost=line.lost,
        winRate=round(line.won * 100 / closed, 1) if closed else None,
        openValue=engine.money(line.open_value),
        target=engine.money(line.target) if line.target else None,
        attainmentPct=(
            round(float(line.won_value / line.target * 100), 1) if line.target else None
        ),
    )


@router.get("/reps", response_model=RepsOut)
async def reps(actor: Reader, c: Context, db: Db) -> RepsOut:
    own_only = c.scope.owners is not None and list(c.scope.owners) == [actor.user.id]
    lines = await engine.reps(db, c)
    if "amount" in current().hidden:
        # Ranked by money won otherwise; with deal value hidden the order must not tell it.
        lines = sorted(lines, key=lambda r: (r.owner_id is None, -r.won, -r.leads, r.name))
    rows = [_rep(line, "person" if line.owner_id is not None else "unassigned") for line in lines]
    if own_only:
        # A rep sees their own row and the middle of their team, with no names.
        from janus_api.org.service import teammate_user_ids

        mates = [
            m for m in await teammate_user_ids(db, c.tenant_id, actor.user.id) if m != actor.user.id
        ]
        if mates:
            month = engine.whole_month(c.f, c.today)
            team = await engine.rep_lines(
                db, c, [(person, "") for person in [actor.user.id, *mates]], month
            )
            rows.append(_rep(engine.team_median(team), "median"))
    return RepsOut(
        rows=rows, ownOnly=own_only, targetsShown=engine.whole_month(c.f, c.today) is not None
    )


# ── Losses ──
class LossOut(BaseModel):
    category: str
    label: str
    deals: int
    leads: int
    count: int
    value: str
    pctOfLost: float | None
    stageAtLoss: str | None


@router.get("/losses", response_model=list[LossOut])
async def losses(c: Context, db: Db) -> list[LossOut]:
    lines = await engine.losses(db, c)
    if "amount" in current().hidden:
        lines = sorted(lines, key=lambda r: (-(r.deals + r.leads), r.category))
    total = sum(line.deals + line.leads for line in lines)
    return [
        LossOut(
            category=line.category,
            label=line.label,
            deals=line.deals,
            leads=line.leads,
            count=line.deals + line.leads,
            value=engine.money(line.value),
            pctOfLost=engine.pct(line.deals + line.leads, total),
            stageAtLoss=line.stage,
        )
        for line in lines
    ]


# ── Response ──
class ResponseFigures(BaseModel):
    leadsIn: int
    touched: int
    contactedFast: int
    contactedFastPct: float | None
    notContacted: int
    speedMedianMinutes: float | None
    speedP90Minutes: float | None
    firstWaits: int
    frtMedianMinutes: float | None
    frtP90Minutes: float | None
    waits: int
    replied: int
    replyMedianMinutes: float | None
    replyP90Minutes: float | None
    slaMeasured: int
    slaMet: int
    slaMetPct: float | None
    missed: int
    autoReplied: int


class AgentOut(BaseModel):
    userId: str | None
    name: str
    waits: int
    replied: int
    frtMedianMinutes: float | None
    replyMedianMinutes: float | None
    slaMetPct: float | None
    missed: int
    waitingNow: int


class HeatCell(BaseModel):
    weekday: int
    hour: int
    waits: int
    medianMinutes: float | None


class ResponseOut(BaseModel):
    period: PeriodOut
    previous: PeriodOut | None
    current: ResponseFigures
    before: ResponseFigures | None
    waitingNow: int
    oldestWaitMinutes: float | None
    agents: list[AgentOut]
    heatmap: list[HeatCell]


def _response(r: engine.Response) -> ResponseFigures:
    return ResponseFigures(
        leadsIn=r.leads_in,
        touched=r.touched,
        contactedFast=r.contacted_fast,
        contactedFastPct=engine.pct(r.contacted_fast, r.leads_in),
        notContacted=r.not_contacted,
        speedMedianMinutes=r.speed_median,
        speedP90Minutes=r.speed_p90,
        firstWaits=r.first_waits,
        frtMedianMinutes=r.frt_median,
        frtP90Minutes=r.frt_p90,
        waits=r.waits,
        replied=r.replied,
        replyMedianMinutes=r.reply_median,
        replyP90Minutes=r.reply_p90,
        slaMeasured=r.sla_measured,
        slaMet=r.sla_met,
        slaMetPct=engine.pct(r.sla_met, r.sla_measured),
        missed=r.missed,
        autoReplied=r.auto_replied,
    )


@router.get("/response", response_model=ResponseOut)
async def response(c: Context, db: Db, compare: CompareQ = "previous") -> ResponseOut:
    now = await engine.response(db, c)
    before_f = c.f.compared(compare)
    before = await engine.response(db, c.at(before_f)) if before_f else None
    return ResponseOut(
        period=PeriodOut(start=c.f.start, end=c.f.end, days=c.f.days),
        previous=_period(before_f),
        current=_response(now),
        before=_response(before) if before else None,
        waitingNow=now.waiting_now,
        oldestWaitMinutes=now.oldest_wait_minutes,
        agents=[
            AgentOut(
                userId=str(a.user_id) if a.user_id is not None else None,
                name=a.name,
                waits=a.waits,
                replied=a.replied,
                frtMedianMinutes=a.frt_median,
                replyMedianMinutes=a.reply_median,
                slaMetPct=engine.pct(a.sla_met, a.sla_measured),
                missed=a.missed,
                waitingNow=a.waiting_now,
            )
            for a in await engine.agents(db, c)
        ],
        heatmap=[
            HeatCell(weekday=d, hour=h, waits=n, medianMinutes=m)
            for d, h, n, m in await engine.heatmap(db, c)
        ],
    )


# ── Trend ──
class TrendPoint(BaseModel):
    bucket: date
    # None for a share, average or median in a bucket with nothing to measure.
    value: str | None
    previousBucket: date | None
    previous: str | None


class TrendOut(BaseModel):
    metric: str
    bucket: str
    points: list[TrendPoint]
    # True when the metric is money and the asker's role hides deal value: no points are sent.
    hidden: bool = False


TrendMetric = Literal[
    "leads", "contacted_fast", "won_deals", "won_value", "win_rate", "avg_deal", "cycle"
]
MONEY_METRICS = ("won_value", "avg_deal")


def _fmt(metric: str, value: Decimal | None) -> str | None:
    if value is None:
        return None
    if metric in MONEY_METRICS:
        return engine.money(value)
    if metric in ("contacted_fast", "win_rate", "cycle"):
        return format(Decimal(value).quantize(Decimal("0.1")), "f")
    return str(int(value))


@router.get("/trend", response_model=TrendOut)
async def trend(
    c: Context,
    db: Db,
    metric: TrendMetric = "leads",
    bucket: Literal["day", "week", "month"] = "day",
    compare: CompareQ = "previous",
) -> TrendOut:
    if bucket == "day" and c.f.days > 186:
        raise ApiError("too_many_points", "Show a period this long by week or month.", 422)
    if metric in MONEY_METRICS and "amount" in current().hidden:
        return TrendOut(metric=metric, bucket=bucket, points=[], hidden=True)
    now = await engine.trend(db, c, metric, bucket)
    before_f = c.f.compared(compare)
    before = await engine.trend(db, c.at(before_f), metric, bucket) if before_f else []
    points = []
    for i, (b, v) in enumerate(now):
        pb = before[i] if i < len(before) else None
        points.append(
            TrendPoint(
                bucket=b,
                value=_fmt(metric, v),
                previousBucket=pb[0] if pb else None,
                previous=_fmt(metric, pb[1]) if pb else None,
            )
        )
    return TrendOut(metric=metric, bucket=bucket, points=points)


# ── The CRM assistant (Janus Intelligence in CRM & Sales) ──
class AssistantIn(BaseModel):
    question: str = Field(min_length=2, max_length=500)


class AssistantItem(BaseModel):
    label: str
    detail: str
    href: str


class NeedsChoice(BaseModel):
    label: str
    value: str


class NeedsOut(BaseModel):
    """What Janus must know before it can propose: which record, person, stage or reason."""

    question: str
    choices: list[NeedsChoice]


class AssistantOut(BaseModel):
    question: str
    answer: str
    mode: Literal["rules", "ai"]
    intent: str | None
    items: list[AssistantItem]
    canAnswer: list[str]
    # Changes Janus prepared for this person to approve (crm/ai_actions); nothing is made yet.
    proposals: list[ActionOut] = []
    needs: NeedsOut | None = None
    # Set when the company has an AI key but Janus rules answered instead: the provider's rate
    # limit was reached, it failed, or this month's AI budget is used up. The answer says so too.
    fallback: Literal["rate_limited", "provider_error", "budget"] | None = None
    # The table (and chart) under the answer, every figure worked out by Janus (crm/reports).
    report: Report | None = None
    # Asked to download, draw or copy the report ("export this"): the page does it once.
    reportAction: Literal["csv", "excel", "chart", "copy"] | None = None


@router.post("/assistant", response_model=AssistantOut)
async def assistant(data: AssistantIn, c: Context, db: Db, actor: Reader) -> AssistantOut:
    """A salesperson's question, answered from their own CRM (their scope), this month; or a
    request for sales work, prepared as changes they approve."""
    from janus_api.ai import chats
    from janus_api.crm import assistant as crm_assistant

    question = data.question.strip()
    found, mode = await crm_assistant.ask(db, c, question, actor)
    needs = (
        NeedsOut(
            question=found.needs.question,
            choices=[NeedsChoice(label=a, value=b) for a, b in found.needs.choices],
        )
        if found.needs
        else None
    )
    out = AssistantOut(
        question=question,
        answer=found.text,
        mode=mode,
        intent=found.intent,
        items=[AssistantItem(label=i.label, detail=i.detail, href=i.href) for i in found.items],
        canAnswer=crm_assistant.CAN_ANSWER,
        proposals=found.proposals,
        needs=needs,
        fallback=found.fallback,
        report=found.report,
        reportAction=found.report_action,
    )
    meta: dict[str, object] = {
        "mode": mode,
        "fallback": found.fallback,
        "intent": found.intent,
        "items": [i.model_dump() for i in out.items],
    }
    if out.proposals:
        # The cards as they were, so they redraw after a reload (GET /v1/ai/actions?ids= for now).
        meta["proposals"] = [p.model_dump(mode="json") for p in out.proposals]
        meta["proposalIds"] = [p.id for p in out.proposals]
    if needs:
        meta["needs"] = needs.model_dump()
    if found.report is not None:
        # Kept with the answer, so the table and chart redraw after a reload.
        meta["report"] = found.report.model_dump(mode="json")
    # Kept in the asker's own chat, which nobody else can read.
    await chats.save_turn(db, c.tenant_id, c.scope.user_id, "crm-sales", question, found.text, meta)
    return out


# ── What needs this person, for Notifications ──
class NeedOut(BaseModel):
    kind: Literal["overdue", "due_today", "follow_up", "quiet", "not_contacted"]
    count: int
    text: str
    severity: Literal["high", "medium", "low"]
    ask: str


@router.get("/needs-you", response_model=list[NeedOut])
async def needs_you(c: Context, db: Db) -> list[NeedOut]:
    """This person's own CRM work waiting on them (their team's, for a manager), most urgent
    first. Each opens Janus Intelligence with the question that lists the records."""
    from sqlalchemy import select

    from janus_api.crm import assistant as crm_assistant
    from janus_api.crm.models import Activity

    start, end = engine.bounds(c.clock, c.today, c.today)
    today = select(Activity.id).where(
        *engine.activity_where(c),
        Activity.kind != "note",
        Activity.completed_at.is_(None),
        Activity.due_at >= start,
        Activity.due_at < end,
    )
    counts = [
        ("overdue", await engine._count(db, engine.overdue_activity_ids(c)), "high"),
        ("follow_up", await engine._count(db, engine.overdue_followup_ids(c)), "high"),
        ("due_today", await engine._count(db, today), "medium"),
        ("quiet", await engine._count(db, crm_assistant._quiet_deal_ids(c)), "medium"),
        ("not_contacted", await engine._count(db, engine.not_contacted_ids(c)), "medium"),
    ]
    words = {
        "overdue": ("overdue task", "overdue tasks", "What follow-ups are due today?"),
        "follow_up": (
            "lead past its follow-up date",
            "leads past their follow-up date",
            "What follow-ups are due today?",
        ),
        "due_today": ("task due today", "tasks due today", "What follow-ups are due today?"),
        "quiet": (
            "deal going quiet or past its close date",
            "deals going quiet or past their close date",
            "Which deals are stuck?",
        ),
        "not_contacted": (
            "new lead nobody has called",
            "new leads nobody has called",
            "Which new leads have nobody contacted?",
        ),
    }
    return [
        NeedOut(
            kind=kind,  # type: ignore[arg-type]
            count=n,
            text=f"{n} {words[kind][0] if n == 1 else words[kind][1]}",
            severity=severity,  # type: ignore[arg-type]
            ask=words[kind][2],
        )
        for kind, n, severity in counts
        if n
    ]


# ── What changed ──
class HighlightOut(BaseModel):
    tone: Literal["good", "bad", "info"]
    text: str
    metric: str | None
    bucket: str | None


@router.get("/highlights", response_model=list[HighlightOut])
async def highlights(c: Context, db: Db, compare: CompareQ = "previous") -> list[HighlightOut]:
    """Up to five plain sentences on what changed and what needs attention, worst first."""
    before_f = c.f.compared(compare)
    found = await engine.highlights(db, c, c.at(before_f) if before_f else None, source_label)
    hidden = current().hidden
    if "amount" in hidden:
        # Deal value hidden for this role: no line about money won, and no "worth ₹…".
        found = [h for h in found if h.metric not in MONEY_METRICS]
    return [
        HighlightOut(
            tone=h.tone,
            text=scrub_text(h.text, hidden).replace(" worth ₹ (hidden)", ""),
            metric=h.metric,
            bucket=h.bucket,
        )
        for h in found
    ]


# ── This month ──
class TargetOut(BaseModel):
    monthStart: date
    monthEnd: date
    today: date
    won: str
    wonDeals: int
    target: str | None
    targetOf: str
    pctOfTarget: float | None
    daysTotal: int
    daysGone: int
    # None until the month's 7th day (too early to project a pace).
    onTrack: str | None
    onTrackPct: float | None
    neededPerDay: str | None
    closingDeals: int
    closingValue: str
    closingWeighted: str


@router.get("/target", response_model=TargetOut)
async def target(c: Context, db: Db) -> TargetOut:
    """This calendar month so far against the bookings target, and what is due to close."""
    t = await engine.target(db, c)

    def share(part: Decimal) -> float | None:
        return round(float(part * 100 / t.target), 1) if t.target else None

    return TargetOut(
        monthStart=t.month_start,
        monthEnd=t.month_end,
        today=t.today,
        won=engine.money(t.won),
        wonDeals=t.won_deals,
        target=engine.money(t.target) if t.target is not None else None,
        targetOf=t.target_of,
        pctOfTarget=share(t.won),
        daysTotal=t.days_total,
        daysGone=t.days_gone,
        onTrack=engine.money(t.on_track) if t.on_track is not None else None,
        onTrackPct=share(t.on_track) if t.on_track is not None else None,
        neededPerDay=engine.money(t.needed_per_day) if t.needed_per_day is not None else None,
        closingDeals=t.closing_deals,
        closingValue=engine.money(t.closing_value),
        closingWeighted=engine.money(t.closing_weighted),
    )


# ── Drill-down ──
class DrillRowOut(BaseModel):
    id: str
    kind: str
    title: str
    detail: str
    owner: str | None
    at: datetime | None
    stage: str | None
    amount: str | None
    minutes: float | None
    href: str


class DrillOut(BaseModel):
    metric: str
    bucket: str | None
    kind: str
    total: int
    rows: list[DrillRowOut]
    nextAfterId: str | None


@router.get("/drill", response_model=DrillOut)
async def drill(
    c: Context,
    db: Db,
    metric: Annotated[str, Query(min_length=1, max_length=40, pattern=r"^[a-z_]+$")],
    bucket: Annotated[str | None, Query(max_length=40, pattern=r"^[a-z0-9_-]+$")] = None,
    after_id: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> DrillOut:
    kind, total, rows = await engine.drill(db, c, metric, bucket, after_id, limit)
    return DrillOut(
        metric=metric,
        bucket=bucket,
        kind=kind,
        total=total,
        rows=[
            DrillRowOut(
                id=str(r.id),
                kind=r.kind,
                title=r.title,
                detail=r.detail,
                owner=r.owner,
                at=r.at,
                stage=r.stage,
                amount=r.amount,
                minutes=r.minutes,
                href=r.href,
            )
            for r in rows
        ],
        nextAfterId=str(rows[-1].id) if len(rows) == limit else None,
    )
