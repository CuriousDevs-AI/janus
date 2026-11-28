"""Sales forecast for one month: goal, won, weighted pipeline closing in the month, rep attainment.

Built on the shared foundations, so the forecast agrees with every other CRM screen:
- goals are the only targets (metric "bookings"): a company or workspace goal, else the sum of the
  people's goals in view, never both;
- a deal counts as won in the month of `won_at`, in the company's clock;
- open deals count only when they are expected to close in the month;
- stage probability comes from the deal's workspace pipeline;
- everything is limited to what the asker may see (CrmScope).
"""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core import calendar as cal
from janus_api.crm import crm_workspace, schemas
from janus_api.crm.crm_access import CrmScope
from janus_api.crm.models import CrmWorkspace, Deal, Lead
from janus_api.goals import schemas as goal_schemas
from janus_api.goals import service as goals
from janus_api.org.overview import CompanyCalendar

METRIC = "bookings"


def _fmt(d: Decimal | int) -> str:
    return format(Decimal(d), ".2f")


def _month(period: str) -> tuple[int, int]:
    year, month = period.split("-")
    return int(year), int(month)


def _owner() -> Any:
    """Who a deal is credited to: its own owner, else its lead's owner."""
    return func.coalesce(Deal.owner_id, Lead.owner_id)


async def _probabilities(db: AsyncSession, tenant_id: int) -> dict[int | None, dict[str, Decimal]]:
    """Stage probability (0–1) per workspace; key None is the default workspace."""
    rows = (
        await db.execute(
            select(CrmWorkspace.id, CrmWorkspace.is_default, CrmWorkspace.pipeline_stages).where(
                CrmWorkspace.tenant_id == tenant_id
            )
        )
    ).all()
    result: dict[int | None, dict[str, Decimal]] = {}
    for crm_id, is_default, stages in rows:
        probs = {
            str(s["key"]): Decimal(str(s.get("probability", 0))) / 100
            for s in (stages or crm_workspace.DEFAULT_STAGES)
        }
        result[crm_id] = probs
        if is_default:
            result[None] = probs
    if None not in result:
        result[None] = {
            str(s["key"]): Decimal(str(s["probability"])) / 100
            for s in crm_workspace.DEFAULT_STAGES
        }
    return result


async def _open_in_month(
    db: AsyncSession, scope: CrmScope, first: date, last: date
) -> list[Any]:
    """Open deals expected to close in the month: (stage, amount, crm_id, credited owner)."""
    return list(
        (
            await db.execute(
                select(Deal.stage, Deal.amount, Deal.crm_id, _owner())
                .select_from(Deal)
                .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
                .where(
                    *scope.deals(),
                    Deal.stage.not_in(["won", "lost"]),
                    Deal.expected_close_at >= first,
                    Deal.expected_close_at <= last,
                )
            )
        ).all()
    )


async def _target(db: AsyncSession, scope: CrmScope, period: str, people: list[int]) -> Decimal:
    """The goal in view: workspace or company goal when it exists, else the people's goals."""
    if scope.owners is None:
        single_workspace = scope.crm_ids is not None and len(scope.crm_ids) == 1
        kind, subject = ("workspace", scope.crm_ids[0]) if single_workspace else ("company", None)
        top = await goals.goal_for(db, scope.tenant_id, METRIC, kind, subject, period)
        if top:
            return top
    if not people:
        return Decimal(0)
    rows = await goals.list_goals(
        db, scope.tenant_id, metric=METRIC, subject_kind="person", period_key=period
    )
    return sum(
        (Decimal(g.amount) for g in rows if g.subjectId and int(g.subjectId) in people),
        Decimal(0),
    )


async def get_forecast(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, period: str
) -> schemas.ForecastOut:
    year, month = _month(period)
    start, end = cal.month_boundaries(year, month, clock.timezone)
    probs = await _probabilities(db, scope.tenant_id)

    won = Decimal(
        await db.scalar(
            select(func.coalesce(func.sum(Deal.amount), 0)).where(
                *scope.deals(), Deal.stage == "won", Deal.won_at >= start, Deal.won_at <= end
            )
        )
        or 0
    )

    buckets: dict[str, list[tuple[Decimal, Decimal]]] = defaultdict(list)
    weighted = Decimal(0)
    for stage, amount, crm_id, _owner_id in await _open_in_month(
        db, scope, start.date(), end.date()
    ):
        p = probs.get(crm_id, probs[None]).get(stage, Decimal(0))
        buckets[stage].append((Decimal(amount), p))
        weighted += Decimal(amount) * p

    # Stage order as the default pipeline lists them.
    order = [str(s["key"]) for s in crm_workspace.DEFAULT_STAGES]
    breakdown = [
        schemas.StageBreakdownItem(
            stage=s,
            count=len(items),
            value=_fmt(sum((a for a, _ in items), Decimal(0))),
            # A percentage, 0–100, as people read it.
            weight=float(items[0][1] * 100) if items else 0.0,
            weightedValue=_fmt(sum((a * p for a, p in items), Decimal(0))),
        )
        for s, items in sorted(
            buckets.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else len(order)
        )
    ]

    people = scope.owners if scope.owners is not None else []
    target = await _target(db, scope, period, people)
    return schemas.ForecastOut(
        period=period,
        targetAmount=_fmt(target),
        weightedPipeline=_fmt(weighted),
        wonToDate=_fmt(won),
        gap=_fmt(max(Decimal(0), target - won)) if target > 0 else _fmt(0),
        stageBreakdown=breakdown,
    )


async def rep_attainment(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, period: str
) -> list[schemas.RepAttainmentOut]:
    """One row per person in view who has a goal, a win or open pipeline this month."""
    year, month = _month(period)
    start, end = cal.month_boundaries(year, month, clock.timezone)
    probs = await _probabilities(db, scope.tenant_id)

    owner = _owner()
    won_rows = (
        await db.execute(
            select(owner, func.coalesce(func.sum(Deal.amount), 0))
            .select_from(Deal)
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .where(
                *scope.deals(),
                Deal.stage == "won",
                and_(Deal.won_at >= start, Deal.won_at <= end),
            )
            .group_by(owner)
        )
    ).all()
    won_by: dict[int, Decimal] = {r[0]: Decimal(r[1]) for r in won_rows if r[0] is not None}

    pipeline_by: dict[int, Decimal] = defaultdict(Decimal)
    for stage, amount, crm_id, person in await _open_in_month(
        db, scope, start.date(), end.date()
    ):
        if person is not None:
            pipeline_by[person] += Decimal(amount) * probs.get(crm_id, probs[None]).get(
                stage, Decimal(0)
            )

    goal_rows = await goals.list_goals(
        db, scope.tenant_id, metric=METRIC, subject_kind="person", period_key=period
    )
    target_by = {
        int(g.subjectId): Decimal(g.amount)
        for g in goal_rows
        if g.subjectId and (scope.owners is None or int(g.subjectId) in scope.owners)
    }

    people = set(won_by) | set(pipeline_by) | set(target_by)
    if not people:
        return []
    names = {
        int(r.id): str(r.name)
        for r in await db.execute(text("SELECT id, name FROM app_member_names()"))
    }
    result = []
    for person in people:
        target = target_by.get(person, Decimal(0))
        won = won_by.get(person, Decimal(0))
        pct = (won / target * 100) if target > 0 else Decimal(0)
        result.append(
            schemas.RepAttainmentOut(
                ownerId=str(person),
                name=names.get(person, "A former member"),
                targetAmount=_fmt(target),
                wonAmount=_fmt(won),
                attainmentPct=f"{pct:.1f}",
                weightedPipeline=_fmt(pipeline_by.get(person, Decimal(0))),
            )
        )
    return sorted(result, key=lambda r: (-Decimal(r.attainmentPct), -Decimal(r.wonAmount)))


async def set_target(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    data: schemas.TargetIn,
    crm_id: int | None = None,
) -> schemas.TargetOut:
    """A monthly bookings goal for a person, a workspace, or the company, kept in goals only."""
    if data.ownerId:
        kind, subject = "person", data.ownerId
    elif crm_id is not None:
        kind, subject = "workspace", str(crm_id)
    else:
        kind, subject = "company", None
    goal = await goals.upsert(
        db,
        tenant_id,
        user_id,
        goal_schemas.GoalIn(
            metric=METRIC,
            subjectKind=kind,
            subjectId=subject,
            periodKey=data.period,
            amount=data.targetAmount,
        ),
    )
    return schemas.TargetOut(
        id=goal.id,
        ownerId=data.ownerId,
        period=data.period,
        targetAmount=goal.amount,
        createdAt=goal.createdAt,
    )


async def list_targets(
    db: AsyncSession,
    tenant_id: int,
    period: str | None = None,
    crm_id: int | None = None,
) -> list[schemas.TargetOut]:
    rows = await goals.list_goals(db, tenant_id, metric=METRIC, period_key=period)
    if crm_id is not None:
        rows = [g for g in rows if g.subjectKind != "workspace" or g.subjectId == str(crm_id)]
    names = {
        int(r.id): str(r.name)
        for r in await db.execute(text("SELECT id, name FROM app_member_names()"))
    }
    return [
        schemas.TargetOut(
            id=g.id,
            ownerId=g.subjectId if g.subjectKind == "person" else None,
            ownerName=(
                names.get(int(g.subjectId), "A former member")
                if g.subjectKind == "person" and g.subjectId
                else "Team"
            ),
            period=g.periodKey,
            targetAmount=g.amount,
            createdAt=g.createdAt,
        )
        for g in rows
    ]
