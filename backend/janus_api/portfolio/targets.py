"""Each company's monthly targets for leads, value won and money collected.

Reads and writes through the goals module; keeps the legacy portfolio_targets table in sync.
"""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.goals import schemas as goal_schemas
from janus_api.goals import service as goals
from janus_api.portfolio import schemas
from janus_api.portfolio.access import enter_company
from janus_api.portfolio.models import PortfolioTarget

METRICS = ("leads", "won_value", "collected")


async def targets_view(db: AsyncSession, tenant_id: int, *, money: bool) -> schemas.Targets:
    goal_rows = await goals.list_goals(db, tenant_id, subject_kind="company", period_key="monthly")
    rows: dict[str, str] = {g.metric: g.amount for g in goal_rows if g.metric in METRICS}

    def value(metric: str) -> str | None:
        return rows.get(metric)

    return schemas.Targets(
        leads=value("leads"),
        wonValue=value("won_value"),
        collected=value("collected") if money else None,
    )


async def set_targets(
    db: AsyncSession,
    user_id: int,
    current_tenant: int,
    company_id: str,
    data: schemas.TargetsUpdate,
    ip: str,
) -> schemas.Targets:
    """Sets or clears the company's monthly targets. Only its Owner sets them."""
    try:
        tenant_id = await enter_company(db, user_id, company_id, "owner")
        for metric, value in (
            ("leads", data.leads),
            ("won_value", data.wonValue),
            ("collected", data.collected),
        ):
            if value is not None:
                goal_data = goal_schemas.GoalIn(
                    metric=metric,
                    subjectKind="company",
                    subjectId=None,
                    periodKey="monthly",
                    amount=value,
                )
                await goals.upsert(db, tenant_id, user_id, goal_data)
            else:
                # Delete from goals if clearing
                existing = await goals.list_goals(
                    db, tenant_id, metric=metric, subject_kind="company", period_key="monthly"
                )
                for g in existing:
                    await goals.delete_goal(db, tenant_id, user_id, int(g.id))

            # Keep legacy table in sync
            row = await db.scalar(
                select(PortfolioTarget).where(
                    PortfolioTarget.tenant_id == tenant_id, PortfolioTarget.metric == metric
                )
            )
            if value is None:
                if row is not None:
                    await db.delete(row)
            elif row is None:
                db.add(
                    PortfolioTarget(
                        tenant_id=tenant_id, metric=metric, monthly=value, updated_by=user_id
                    )
                )
            else:
                row.monthly, row.updated_by, row.updated_at = value, user_id, now()

        record(db, "portfolio.targets_set", user_id=user_id, tenant_id=tenant_id, ip=ip)
        await db.flush()
        from janus_api.portfolio.summary import invalidate_summary
        invalidate_summary(user_id)
        result = await targets_view(db, tenant_id, money=True)
    finally:
        await set_context(db, user_id=user_id, tenant_id=current_tenant)
    return result
