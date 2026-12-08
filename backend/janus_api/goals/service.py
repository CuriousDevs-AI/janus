"""Goal CRUD and roll-up logic."""

from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.money import fmt
from janus_api.core.security import now
from janus_api.goals import schemas
from janus_api.goals.models import Goal


def _out(g: Goal) -> schemas.GoalOut:
    return schemas.GoalOut(
        id=str(g.id),
        metric=g.metric,
        subjectKind=g.subject_kind,
        subjectId=str(g.subject_id) if g.subject_id else None,
        periodKey=g.period_key,
        amount=fmt(g.amount),
        allocation=g.allocation,
        setBy=str(g.set_by),
        createdAt=g.created_at,
        updatedAt=g.updated_at,
    )


async def upsert(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    data: schemas.GoalIn,
) -> schemas.GoalOut:
    subject_id = int(data.subjectId) if data.subjectId else None
    # The unique key treats a missing subject (the company) as always distinct, so two saves at once
    # could both insert. Serialise saves of the same goal for the rest of this transaction.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
        {"k": f"goal:{tenant_id}:{data.metric}:{data.subjectKind}:{subject_id}:{data.periodKey}"},
    )
    existing = await db.scalar(
        select(Goal).where(
            Goal.tenant_id == tenant_id,
            Goal.metric == data.metric,
            Goal.subject_kind == data.subjectKind,
            Goal.subject_id == subject_id if subject_id else Goal.subject_id.is_(None),
            Goal.period_key == data.periodKey,
        )
    )
    if existing:
        existing.amount = data.amount
        existing.allocation = data.allocation
        existing.set_by = user_id
        existing.updated_at = now()
        await db.flush()
        g = existing
    else:
        g = Goal(
            tenant_id=tenant_id,
            metric=data.metric,
            subject_kind=data.subjectKind,
            subject_id=subject_id,
            period_key=data.periodKey,
            amount=data.amount,
            allocation=data.allocation,
            set_by=user_id,
        )
        db.add(g)
        await db.flush()

    record(
        db,
        "goal.set",
        user_id=user_id,
        tenant_id=tenant_id,
        details={
            "goal_id": g.id,
            "metric": g.metric,
            "subject": f"{g.subject_kind}:{g.subject_id}",
            "period": g.period_key,
            "amount": fmt(g.amount),
        },
    )
    return _out(g)


async def list_goals(
    db: AsyncSession,
    tenant_id: int,
    *,
    metric: str | None = None,
    subject_kind: str | None = None,
    subject_id: int | None = None,
    period_key: str | None = None,
) -> list[schemas.GoalOut]:
    q = select(Goal).where(Goal.tenant_id == tenant_id)
    if metric:
        q = q.where(Goal.metric == metric)
    if subject_kind:
        q = q.where(Goal.subject_kind == subject_kind)
    if subject_id is not None:
        q = q.where(Goal.subject_id == subject_id)
    if period_key:
        q = q.where(Goal.period_key == period_key)
    q = q.order_by(Goal.period_key, Goal.subject_kind, Goal.subject_id)
    rows = (await db.scalars(q)).all()
    return [_out(g) for g in rows]


async def delete_goal(db: AsyncSession, tenant_id: int, user_id: int, goal_id: int) -> bool:
    g = await db.scalar(select(Goal).where(Goal.tenant_id == tenant_id, Goal.id == goal_id))
    if not g:
        return False
    record(
        db,
        "goal.deleted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"goal_id": g.id, "metric": g.metric, "period": g.period_key},
    )
    await db.delete(g)
    await db.flush()
    return True


async def person_goals(
    db: AsyncSession, tenant_id: int, metric: str, people: list[int], period_key: str
) -> dict[int, Decimal]:
    """Each person's goal for one metric in a period, for those who have one above zero."""
    if not people:
        return {}
    rows = await db.execute(
        select(Goal.subject_id, Goal.amount).where(
            Goal.tenant_id == tenant_id,
            Goal.metric == metric,
            Goal.subject_kind == "person",
            Goal.subject_id.in_(people),
            Goal.period_key == period_key,
        )
    )
    return {int(subject): Decimal(amount) for subject, amount in rows if amount}


async def set_company_monthly(
    db: AsyncSession, tenant_id: int, user_id: int, metric: str, amount: Decimal | None
) -> None:
    """Sets the company's own monthly goal for one metric, or clears it (amount None)."""
    if amount is not None:
        data = schemas.GoalIn(
            metric=metric, subjectKind="company", subjectId=None, periodKey="monthly", amount=amount
        )
        await upsert(db, tenant_id, user_id, data)
        return
    for goal in await list_goals(
        db, tenant_id, metric=metric, subject_kind="company", period_key="monthly"
    ):
        await delete_goal(db, tenant_id, user_id, int(goal.id))
