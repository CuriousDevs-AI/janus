"""Sales forecast for one month: goal, won, weighted pipeline closing in the month, rep attainment.

Built on the shared foundations, so the forecast agrees with every other CRM screen:
- goals are the only targets (metric "bookings"), found by `month_target`: a person's own goal, a
  workspace or company goal, else the sum of the goals of the people in view, never both;
- a deal counts as won in the month of `won_at`, in the company's clock;
- open deals count only when they are expected to close in the month;
- stage probability comes from the deal's workspace pipeline;
- everything is limited to what the asker may see (CrmScope).
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core import calendar as cal
from janus_api.crm import crm_workspace, schemas
from janus_api.crm.crm_access import CrmScope
from janus_api.crm.models import CrmMember, CrmWorkspace, Deal, Lead
from janus_api.goals import schemas as goal_schemas
from janus_api.goals import service as goals
from janus_api.org.overview import CompanyCalendar

METRIC = "bookings"


def _value_shown() -> bool:
    """Whether the asker may see deal value (crm/field_security); money figures are removed from
    the answer by the route, but an order by value must be avoided here."""
    from janus_api.crm.field_security import current

    return "amount" not in current().hidden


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


def _mine(scope: CrmScope, pool: bool) -> list[Any]:
    """A rep's deals are those credited to them; the unassigned pool counts only for people who
    hand leads out (as on the Overview, Customers and Analytics)."""
    if scope.owners is None or pool:
        return []
    return [_owner().in_(scope.owners)]


async def _open_in_month(
    db: AsyncSession, scope: CrmScope, first: date, last: date, pool: bool = True
) -> list[Any]:
    """Open deals expected to close in the month: (stage, amount, crm_id, credited owner,
    forecast category)."""
    return list(
        (
            await db.execute(
                select(Deal.stage, Deal.amount, Deal.crm_id, _owner(), Deal.forecast_category)
                .select_from(Deal)
                .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
                .where(
                    *scope.deals(),
                    Deal.stage.not_in(["won", "lost"]),
                    Deal.expected_close_at >= first,
                    Deal.expected_close_at <= last,
                    *_mine(scope, pool),
                )
            )
        ).all()
    )


async def month_target(
    db: AsyncSession,
    tenant_id: int,
    period: str,
    owners: Sequence[int] | None,
    crm_ids: Sequence[int] | None,
) -> tuple[Decimal | None, str]:
    """The month's bookings target for a view, the one rule Forecast and Sales Analytics share.

    One person in view: their own goal. Otherwise the workspace's goal (one workspace in view),
    else the company's (whole company in view), else the sum of the goals of the people in view.
    For the whole company "the people in view" is everyone in the company, or the members of the
    workspace in view when it has members. Returns (None, "") when nothing is set, and where the
    figure came from: "person", "workspace", "company" or "people".
    """
    from janus_api.goals.models import Goal

    def one(kind: str, subject: int | None) -> Any:
        return select(Goal.amount).where(
            Goal.tenant_id == tenant_id,
            Goal.metric == METRIC,
            Goal.subject_kind == kind,
            Goal.subject_id == subject if subject is not None else Goal.subject_id.is_(None),
            Goal.period_key == period,
        )

    if owners is not None and len(owners) == 1:
        got = await db.scalar(one("person", owners[0]))
        return (Decimal(got), "person") if got is not None else (None, "")
    if owners is not None and not owners:
        return None, ""
    if crm_ids is not None and len(crm_ids) == 1:
        got = await db.scalar(one("workspace", crm_ids[0]))
        if got is not None:
            return Decimal(got), "workspace"
    if owners is None:
        got = await db.scalar(one("company", None))
        if got is not None:
            return Decimal(got), "company"
    people = list(owners) if owners is not None else await _people_in(db, tenant_id, crm_ids)
    q = select(func.sum(Goal.amount)).where(
        Goal.tenant_id == tenant_id,
        Goal.metric == METRIC,
        Goal.subject_kind == "person",
        Goal.period_key == period,
    )
    if people is not None:
        q = q.where(Goal.subject_id.in_(people))
    total = await db.scalar(q)
    return (Decimal(total), "people") if total is not None else (None, "")


async def _people_in(
    db: AsyncSession, tenant_id: int, crm_ids: Sequence[int] | None
) -> list[int] | None:
    """Everyone who works in the workspaces in view (None: everyone in the company).

    A workspace with no members is open to everyone with CRM access, so it counts everyone.
    """
    from janus_api.org.models import Membership

    active = select(Membership.user_id).where(
        Membership.tenant_id == tenant_id, Membership.status == "active"
    )
    if crm_ids is None:
        return list((await db.scalars(active)).all())
    with_members = set(
        (
            await db.scalars(
                select(CrmMember.crm_id).where(
                    CrmMember.tenant_id == tenant_id, CrmMember.crm_id.in_(crm_ids)
                )
            )
        ).all()
    )
    if any(c not in with_members for c in crm_ids):
        return list((await db.scalars(active)).all())
    rows = await db.scalars(
        active.join(
            CrmMember,
            (CrmMember.membership_id == Membership.id) & (CrmMember.tenant_id == tenant_id),
        ).where(CrmMember.crm_id.in_(crm_ids))
    )
    return list(dict.fromkeys(rows.all()))


async def get_forecast(
    db: AsyncSession, scope: CrmScope, clock: CompanyCalendar, period: str, *, pool: bool = True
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
    commit, best = Decimal(0), Decimal(0)
    for stage, amount, crm_id, _owner_id, category in await _open_in_month(
        db, scope, start.date(), end.date(), pool
    ):
        p = probs.get(crm_id, probs[None]).get(stage, Decimal(0))
        buckets[stage].append((Decimal(amount), p))
        weighted += Decimal(amount) * p
        # The rep's own call on the deal (or the stage's default when they have not made one).
        if category == "commit":
            commit += Decimal(amount)
        elif category == "best_case":
            best += Decimal(amount)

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

    goal, target_of = await month_target(db, scope.tenant_id, period, scope.owners, scope.crm_ids)
    target = goal or Decimal(0)
    return schemas.ForecastOut(
        period=period,
        targetAmount=_fmt(target),
        targetOf=target_of,
        weightedPipeline=_fmt(weighted),
        wonToDate=_fmt(won),
        gap=_fmt(max(Decimal(0), target - won)) if target > 0 else _fmt(0),
        stageBreakdown=breakdown,
        commit=_fmt(won + commit),
        bestCase=_fmt(won + commit + best),
        slipped=await _bucket(db, scope, pool, Deal.expected_close_at < start.date()),
        undated=await _bucket(db, scope, pool, Deal.expected_close_at.is_(None)),
    )


SHOWN = 10


async def _bucket(
    db: AsyncSession, scope: CrmScope, pool: bool, when: Any
) -> schemas.ForecastBucket:
    """Open deals in view matching `when` (slipped or undated): totals and the largest few."""
    from janus_api.crm.analytics import names as member_names

    base = (
        select(Deal.id, Deal.name, Deal.amount, Deal.stage, _owner(), Deal.expected_close_at)
        .select_from(Deal)
        .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
        .where(*scope.deals(), Deal.stage.not_in(["won", "lost"]), when, *_mine(scope, pool))
    )
    total = (
        await db.execute(select(func.count(), func.coalesce(func.sum(base.subquery().c.amount), 0)))
    ).one()
    # Largest first, unless deal value is hidden from the asker: then the order would tell it.
    order = [Deal.amount.desc()] if _value_shown() else [Deal.expected_close_at.asc().nulls_last()]
    rows = (await db.execute(base.order_by(*order, Deal.id).limit(SHOWN))).all()
    names = await member_names(db) if rows else {}
    return schemas.ForecastBucket(
        count=int(total[0]),
        value=_fmt(Decimal(total[1])),
        deals=[
            schemas.ForecastDeal(
                id=str(r[0]),
                name=r[1],
                amount=_fmt(Decimal(r[2])),
                stage=r[3],
                owner=names.get(r[4]) if r[4] is not None else None,
                expectedCloseAt=r[5],
            )
            for r in rows
        ],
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
    for stage, amount, crm_id, person, _category in await _open_in_month(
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
        pct = f"{won / target * 100:.1f}" if target > 0 else None
        result.append(
            schemas.RepAttainmentOut(
                ownerId=str(person),
                name=names.get(person, "A former member"),
                targetAmount=_fmt(target),
                wonAmount=_fmt(won),
                attainmentPct=pct,
                weightedPipeline=_fmt(pipeline_by.get(person, Decimal(0))),
            )
        )
    if not _value_shown():
        # Deal value hidden from the asker: by name, so the order does not rank what they won.
        return sorted(result, key=lambda r: r.name.casefold())
    # People with a target first, by attainment; then those without, by what they won.
    return sorted(
        result,
        key=lambda r: (
            r.attainmentPct is None,
            -Decimal(r.attainmentPct or 0),
            -Decimal(r.wonAmount),
        ),
    )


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
