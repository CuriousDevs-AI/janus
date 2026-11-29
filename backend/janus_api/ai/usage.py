"""AI Usage & Cost: what the company's AI has cost this month, over every call, and its budgets.

Every figure is summed on the server over the whole month, never from a page of calls, so a busy
month reads the same as a quiet one. The month is India's calendar month.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai import gateway, schemas
from janus_api.ai.models import AIUsage
from janus_api.core.config import get_settings

IST = ZoneInfo("Asia/Kolkata")
RECENT = 25

# What each feature is, in words people use.
FEATURES = {
    "chat_suggest": "Reply suggestions in Chats",
    "chat_summary": "Chat summaries",
    "knowledge_test": "Knowledge test answers",
    "crm_assistant": "Janus Intelligence (CRM)",
    "sales_agent": "Sales Morning Agent briefs",
    "portfolio_question": "Janus Intelligence (Portfolio and departments)",
    "workflow": "Workflow AI steps",
    "connection_test": "Key tests",
}


class Line(BaseModel):
    name: str
    calls: int
    costUsd: Decimal


class Budget(BaseModel):
    name: str
    covers: str
    spentUsd: Decimal
    capUsd: Decimal


class UsageSummary(BaseModel):
    month: str
    calls: int
    failed: int
    tokens: int
    costUsd: Decimal
    costEstimated: bool
    byModel: list[Line]
    byFeature: list[Line]
    budgets: list[Budget]
    recent: list[schemas.UsageOut]


def month_bounds(month: str | None) -> tuple[str, datetime, datetime]:
    local = datetime.now(IST)
    if month:
        year, mon = (int(part) for part in month.split("-"))
        local = local.replace(year=year, month=mon)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
    return start.strftime("%Y-%m"), start.astimezone(UTC), end.astimezone(UTC)


def feature_name(feature: str) -> str:
    return FEATURES.get(feature) or feature.replace("_", " ").capitalize()


async def summary(db: AsyncSession, month: str | None) -> UsageSummary:
    from janus_api.knowledge.service import CHAT_FEATURES, chat_ai_monthly_usd

    label, start, end = month_bounds(month)
    window = [AIUsage.created_at >= start, AIUsage.created_at < end]
    cost = func.coalesce(func.sum(AIUsage.cost_usd), 0)
    calls, failed, tokens, total, estimated = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(AIUsage.status == "failed"),
                func.coalesce(
                    func.sum(
                        func.coalesce(AIUsage.input_tokens, 0)
                        + func.coalesce(AIUsage.output_tokens, 0)
                    ),
                    0,
                ),
                cost,
                # Janus prices each call from its token counts and the provider's published rates.
                func.count(AIUsage.cost_usd),
            ).where(*window)
        )
    ).one()

    async def lines(*columns: Any) -> list[Any]:
        rows = await db.execute(
            select(*columns, func.count(), cost)
            .where(*window)
            .group_by(*columns)
            .order_by(cost.desc(), func.count().desc())
        )
        return list(rows.all())

    by_model = [
        Line(name=f"{row[0]} · {row[1]}", calls=int(row[2]), costUsd=Decimal(row[3]))
        for row in await lines(AIUsage.model, AIUsage.provider)
    ]
    by_feature = [
        Line(name=feature_name(str(row[0])), calls=int(row[1]), costUsd=Decimal(row[2]))
        for row in await lines(AIUsage.feature)
    ]

    async def spent(features: tuple[str, ...]) -> Decimal:
        value = await db.scalar(select(cost).where(*window, AIUsage.feature.in_(features)))
        return Decimal(value or 0)

    budgets = [
        Budget(
            name="AI help in chats",
            covers="Reply suggestions, chat summaries, Knowledge test answers, Janus"
            " Intelligence in CRM and the Sales Morning Agent. When it is used up, these answer"
            " from your records only until the 1st.",
            spentUsd=await spent(CHAT_FEATURES),
            capUsd=chat_ai_monthly_usd(),
        ),
        Budget(
            name="Portfolio and department questions",
            covers="Janus Intelligence questions answered with a model in the Portfolio, Business"
            " and department chats. When it is used up, Janus rules answer until the 1st.",
            spentUsd=await spent(("portfolio_question",)),
            capUsd=get_settings().portfolio_ai_monthly_usd,
        ),
    ]
    recent = await db.scalars(
        select(AIUsage).where(*window).order_by(AIUsage.id.desc()).limit(RECENT)
    )
    return UsageSummary(
        month=label,
        calls=int(calls),
        failed=int(failed),
        tokens=int(tokens),
        costUsd=Decimal(total),
        costEstimated=bool(estimated),
        byModel=by_model,
        byFeature=by_feature,
        budgets=budgets,
        recent=[gateway.usage_out(row) for row in recent],
    )
