"""CRM dashboard and reports: live stats, funnel, rep leaderboard, source breakdown, trends.

Every figure here is computed for one CrmScope (whose records and which workspaces the asker may
see) and in the company's own clock (CompanyCalendar), so a rep sees their own numbers, a manager
their team's, and "today" and "this month" mean the company's day and month. A deal counts as won
on the day it was won (`won_at`), never on its last edit.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Date, and_, cast, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core import calendar as cal
from janus_api.crm import schemas
from janus_api.crm.crm_access import CrmScope
from janus_api.crm.models import Activity, Deal, Lead
from janus_api.org.overview import CompanyCalendar

LEAD_STAGES = ["new", "contacted", "qualified", "converted", "lost"]
CLOSED_LEAD_STAGES = ("converted", "lost")


def _day(column: Any, clock: CompanyCalendar) -> Any:
    """The company's calendar day an instant falls on."""
    return cast(func.timezone(clock.timezone, column), Date)


def _month(column: Any, clock: CompanyCalendar) -> Any:
    return func.to_char(func.timezone(clock.timezone, column), "YYYY-MM")


def _last_months(today: date, months: int) -> list[str]:
    """The last `months` calendar months ending with this one, oldest first, none skipped."""
    index = today.year * 12 + today.month - 1
    return [
        f"{(i // 12):04d}-{(i % 12) + 1:02d}" for i in range(index - months + 1, index + 1)
    ]


def _deal_owner() -> Any:
    """Who a deal is credited to: its own owner, else its lead's owner."""
    return func.coalesce(Deal.owner_id, Lead.owner_id)


async def dashboard_stats(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, *, pool: bool = True
) -> schemas.DashboardStats:
    lead_f = scope.leads()
    deal_f = scope.deals()
    if scope.owners is not None and not pool:
        # A rep's deals are those credited to them, as in Analytics; the unassigned pool counts
        # only for people who hand leads out.
        owned_leads = select(Lead.id).where(
            Lead.tenant_id == scope.tenant_id, Lead.owner_id.in_(scope.owners)
        )
        deal_f.append(
            or_(
                Deal.owner_id.in_(scope.owners),
                and_(Deal.owner_id.is_(None), Deal.lead_id.in_(owned_leads)),
            )
        )
    today = cal.today_in(clock.timezone)
    week_start = today - timedelta(days=today.weekday())
    month_start = cal.month_start(today)
    lead_day = _day(Lead.created_at, clock)

    totals = (
        await db.execute(
            select(
                func.count(Lead.id),
                func.count(Lead.id).filter(lead_day == today),
                func.count(Lead.id).filter(lead_day >= week_start),
            ).where(*lead_f)
        )
    ).one()
    total_leads, new_today, new_week = (int(v or 0) for v in totals)

    deal_rows = (
        await db.execute(
            select(Deal.stage, func.count(Deal.id), func.coalesce(func.sum(Deal.amount), 0))
            .where(*deal_f)
            .group_by(Deal.stage)
        )
    ).all()
    counts = {r[0]: int(r[1]) for r in deal_rows}
    values = {r[0]: Decimal(r[2]) for r in deal_rows}
    open_stages = [s for s in counts if s not in ("won", "lost")]

    # "Won this period" is this calendar month in the company's clock.
    won_month = (
        await db.execute(
            select(func.count(Deal.id), func.coalesce(func.sum(Deal.amount), 0)).where(
                *deal_f, Deal.stage == "won", _day(Deal.won_at, clock) >= month_start
            )
        )
    ).one()
    won_all = counts.get("won", 0)
    conversion = (won_all / total_leads * 100) if total_leads > 0 else 0

    avg_cycle = await db.scalar(
        select(func.avg(func.extract("epoch", Deal.won_at - Lead.created_at) / 86400))
        .select_from(Deal)
        .join(Lead, (Lead.tenant_id == Deal.tenant_id) & (Lead.id == Deal.lead_id))
        .where(*deal_f, Deal.stage == "won", Deal.won_at.is_not(None))
    )

    return schemas.DashboardStats(
        totalLeads=total_leads,
        newLeadsToday=new_today,
        newLeadsWeek=new_week,
        openDeals=sum(counts[s] for s in open_stages),
        pipelineValue=format(sum((values[s] for s in open_stages), Decimal(0)), ".2f"),
        wonValue=format(Decimal(won_month[1]), ".2f"),
        wonDeals=int(won_month[0]),
        lostDeals=counts.get("lost", 0),
        conversionRate=f"{conversion:.1f}",
        avgCycleDays=f"{avg_cycle:.1f}" if avg_cycle is not None else None,
    )


async def funnel_data(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, days: int = 30
) -> list[schemas.FunnelData]:
    """Leads that came in over the last `days`, by where they stand now, with their deals' value."""
    start = cal.today_in(clock.timezone) - timedelta(days=days)
    rows = (
        await db.execute(
            select(
                Lead.stage,
                func.count(Lead.id),
                func.coalesce(func.sum(Deal.amount).filter(Deal.stage != "lost"), 0),
            )
            .select_from(Lead)
            .outerjoin(Deal, (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id))
            .where(*scope.leads(), _day(Lead.created_at, clock) >= start)
            .group_by(Lead.stage)
        )
    ).all()
    by_stage = {str(r[0]): (int(r[1]), Decimal(r[2])) for r in rows}
    return [
        schemas.FunnelData(
            stage=s,
            count=by_stage.get(s, (0, Decimal(0)))[0],
            value=format(by_stage.get(s, (0, Decimal(0)))[1], ".2f"),
        )
        for s in LEAD_STAGES
    ]


async def rep_performance(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, days: int = 30
) -> list[schemas.RepPerformance]:
    start = cal.today_in(clock.timezone) - timedelta(days=days)
    lead_f = scope.leads()

    came_in = (
        await db.execute(
            select(Lead.owner_id, func.count(Lead.id))
            .where(*lead_f, _day(Lead.created_at, clock) >= start)
            .group_by(Lead.owner_id)
        )
    ).all()
    leads_map: dict[int | None, int] = {r[0]: int(r[1]) for r in came_in}

    # "Open" means still being worked: not yet converted to a deal and not lost.
    open_now = (
        await db.execute(
            select(Lead.owner_id, func.count(Lead.id))
            .where(*lead_f, Lead.stage.not_in(CLOSED_LEAD_STAGES))
            .group_by(Lead.owner_id)
        )
    ).all()
    open_map: dict[int | None, int] = {r[0]: int(r[1]) for r in open_now}

    owner = _deal_owner()
    won_rows = (
        await db.execute(
            select(owner, func.count(Deal.id), func.coalesce(func.sum(Deal.amount), 0))
            .select_from(Deal)
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .where(*scope.deals(), Deal.stage == "won", _day(Deal.won_at, clock) >= start)
            .group_by(owner)
        )
    ).all()
    won_map: dict[int | None, tuple[int, Decimal]] = {
        r[0]: (int(r[1]), Decimal(r[2])) for r in won_rows
    }

    people = leads_map.keys() | open_map.keys() | won_map.keys()
    names: dict[int, str] = {}
    if any(p is not None for p in people):
        name_rows = await db.execute(text("SELECT id, name FROM app_member_names()"))
        names = {int(r.id): str(r.name) for r in name_rows}

    result = []
    for person in people:
        came = leads_map.get(person, 0)
        won_count, won_value = won_map.get(person, (0, Decimal(0)))
        conversion = (won_count / came * 100) if came > 0 else 0
        result.append(
            schemas.RepPerformance(
                ownerId=str(person) if person is not None else None,
                name=names.get(person, "A former member") if person is not None else "Unassigned",
                leads=came,
                wonDeals=won_count,
                wonValue=format(won_value, ".2f"),
                openLeads=open_map.get(person, 0),
                conversionRate=f"{conversion:.1f}",
            )
        )
    return sorted(result, key=lambda r: (-Decimal(r.wonValue), -r.leads))


async def source_breakdown(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, days: int = 30
) -> list[schemas.SourceBreakdown]:
    start = cal.today_in(clock.timezone) - timedelta(days=days)
    rows = (
        await db.execute(
            select(
                Lead.source,
                func.count(Lead.id),
                func.count(Deal.id).filter(Deal.stage == "won"),
                func.coalesce(func.sum(Deal.amount).filter(Deal.stage == "won"), 0),
            )
            .select_from(Lead)
            .outerjoin(Deal, (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id))
            .where(*scope.leads(), _day(Lead.created_at, clock) >= start)
            .group_by(Lead.source)
        )
    ).all()
    result = []
    for source, leads, won, won_val in rows:
        conversion = (int(won) / int(leads) * 100) if int(leads) > 0 else 0
        src = str(source)
        result.append(
            schemas.SourceBreakdown(
                source=src,
                sourceLabel=schemas._SOURCE_LABELS.get(src, src.replace("_", " ").title()),
                leads=int(leads),
                won=int(won),
                wonValue=format(Decimal(won_val), ".2f"),
                conversionRate=f"{conversion:.1f}",
            )
        )
    return sorted(result, key=lambda r: -r.leads)


async def daily_trend(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, days: int = 30
) -> list[schemas.DailyPoint]:
    start = cal.today_in(clock.timezone) - timedelta(days=days)
    lead_day = _day(Lead.created_at, clock)
    lead_rows = (
        await db.execute(
            select(lead_day, func.count(Lead.id))
            .where(*scope.leads(), lead_day >= start)
            .group_by(lead_day)
        )
    ).all()
    leads_by_day: dict[date, int] = {r[0]: int(r[1]) for r in lead_rows}

    won_day = _day(Deal.won_at, clock)
    won_rows = (
        await db.execute(
            select(won_day, func.count(Deal.id), func.coalesce(func.sum(Deal.amount), 0))
            .where(*scope.deals(), Deal.stage == "won", won_day >= start)
            .group_by(won_day)
        )
    ).all()
    won_by_day: dict[date, tuple[int, Decimal]] = {
        r[0]: (int(r[1]), Decimal(r[2])) for r in won_rows
    }

    return [
        schemas.DailyPoint(
            date=str(d),
            leads=leads_by_day.get(d, 0),
            wonDeals=won_by_day.get(d, (0, Decimal(0)))[0],
            wonValue=format(won_by_day.get(d, (0, Decimal(0)))[1], ".2f"),
        )
        for d in sorted(leads_by_day.keys() | won_by_day.keys())
    ]


async def revenue_trend(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, months: int = 12
) -> list[schemas.RevenueTrendPoint]:
    month = _month(Deal.won_at, clock)
    rows = (
        await db.execute(
            select(
                month.label("month"),
                func.count(Deal.id),
                func.coalesce(func.sum(Deal.amount), 0),
            )
            .where(*scope.deals(), Deal.stage == "won", Deal.won_at.is_not(None))
            .group_by("month")
        )
    ).all()
    by_month = {str(r[0]): (int(r[1]), Decimal(r[2])) for r in rows}
    cumulative = Decimal(0)
    result = []
    for m in _last_months(cal.today_in(clock.timezone), months):
        count, value = by_month.get(m, (0, Decimal(0)))
        cumulative += value
        result.append(
            schemas.RevenueTrendPoint(
                month=m,
                wonDeals=count,
                wonValue=format(value, ".2f"),
                cumulativeValue=format(cumulative, ".2f"),
            )
        )
    return result


async def cycle_trend(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, months: int = 12
) -> list[schemas.CycleTrendPoint]:
    month = _month(Deal.won_at, clock)
    cycle_days = func.extract("epoch", Deal.won_at - Lead.created_at) / 86400
    rows = (
        await db.execute(
            select(month.label("month"), func.avg(cycle_days), func.count(Deal.id))
            .select_from(Deal)
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .where(*scope.deals(), Deal.stage == "won", Deal.won_at.is_not(None))
            .group_by("month")
        )
    ).all()
    by_month: dict[str, tuple[float | None, int]] = {
        str(r[0]): (round(float(r[1]), 1) if r[1] is not None else None, int(r[2])) for r in rows
    }
    return [
        schemas.CycleTrendPoint(
            month=m, avgDays=by_month.get(m, (None, 0))[0], deals=by_month.get(m, (None, 0))[1]
        )
        for m in _last_months(cal.today_in(clock.timezone), months)
    ]


async def activity_stats(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, days: int = 30
) -> list[schemas.ActivityStatsOut]:
    start = cal.today_in(clock.timezone) - timedelta(days=days)
    rows = (
        await db.execute(
            select(Activity.kind, func.count(Activity.id), func.count(Activity.completed_at))
            .where(*scope.activities(), _day(Activity.created_at, clock) >= start)
            .group_by(Activity.kind)
        )
    ).all()
    return sorted(
        [
            schemas.ActivityStatsOut(kind=str(r[0]), count=int(r[1]), completed=int(r[2]))
            for r in rows
        ],
        key=lambda x: -x.count,
    )


