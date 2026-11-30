"""Lead scoring: 0-100 with a Hot / Warm / Cold grade and the reasons, by the company's model.

The model is what an admin set in CRM Management → Lead scoring (crm/scoring_models.py): rules
(crm/scoring_rules.py), a model learned from the company's won and lost leads
(crm/scoring_learn.py), or a blend. Each CRM may have its own; otherwise the company's is used.

A score is stored and shown as it is; the worker recalculates it when something happens on the
lead (crm/background.py rescore_later), once a day for open leads (fading counts days), and in
batches after the model changes or is retrained.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.errors import ApiError
from janus_api.crm import schemas, scoring_learn, scoring_signals
from janus_api.crm.models import CustomFieldDef, Lead, LeadScore
from janus_api.crm.scoring_facts import gather
from janus_api.crm.scoring_models import ActiveModel, Resolver
from janus_api.crm.scoring_rules import (
    Contribution,
    LeadFacts,
    clamp,
    evaluate,
    grade_for,
    top_reasons,
)


@dataclass
class Scored:
    score: int
    grade: str
    reasons: list[dict[str, object]]
    factors: dict[str, float]
    method: str
    rules_score: int
    learned_score: int | None
    version: int


async def custom_labels(db: AsyncSession, tenant_id: int) -> dict[str, str]:
    rows = (
        await db.execute(
            select(CustomFieldDef.id, CustomFieldDef.field_name).where(
                CustomFieldDef.tenant_id == tenant_id
            )
        )
    ).all()
    return {str(i): str(name) for i, name in rows}


def score_facts(
    model: ActiveModel,
    facts: LeadFacts,
    now: datetime,
    custom_names: dict[str, str] | None = None,
) -> Scored:
    labels = scoring_signals.labels()
    rules = evaluate(model.rules, facts, now, labels, custom_names)
    method = model.method
    learned_score: int | None = None
    learned_parts: list[Contribution] = []
    if model.learned is not None and method in ("learned", "blend"):
        signals = [k for k in labels if k not in scoring_signals.NOT_FOR_LEARNING]
        feats = scoring_learn.features(facts, signals)
        learned_score, learned_parts = model.learned.explain(feats, labels)
    if method == "learned" and learned_score is not None:
        score = learned_score
        parts = learned_parts
    elif method == "blend" and learned_score is not None:
        w = model.blend_learned / 100.0
        score = clamp((1 - w) * rules.score + w * learned_score)
        parts = [
            Contribution(p.key, p.label, round(p.points * (1 - w), 1), p.engagement)
            for p in rules.contributions
        ] + [Contribution(p.key, p.label, round(p.points * w, 1)) for p in learned_parts]
    else:
        score = rules.score
        parts = rules.contributions
    factors: dict[str, float] = {}
    for p in parts:
        factors[p.key] = round(factors.get(p.key, 0) + p.points, 1)
    return Scored(
        score=score,
        grade=grade_for(score, model.hot_at, model.warm_at),
        reasons=top_reasons(parts),
        factors=factors,
        method=method,
        rules_score=rules.score,
        learned_score=learned_score,
        version=model.version,
    )


def _out(ls: LeadScore) -> schemas.LeadScoreOut:
    return schemas.LeadScoreOut(
        leadId=str(ls.lead_id),
        score=ls.score,
        factors=ls.score_factors,
        calculatedAt=ls.calculated_at,
        grade=ls.grade,
        reasons=[schemas.ScoreReason.model_validate(r) for r in (ls.reasons or [])],
        method=ls.method or "rules",
        rulesScore=ls.rules_score,
        learnedScore=ls.learned_score,
        modelVersion=ls.model_version or 0,
    )


async def store(
    db: AsyncSession, tenant_id: int, lead_id: int, result: Scored, now: datetime
) -> LeadScore:
    values = {
        "score": result.score,
        "score_factors": result.factors,
        "calculated_at": now,
        "grade": result.grade,
        "reasons": result.reasons,
        "method": result.method,
        "model_version": result.version,
        "rules_score": result.rules_score,
        "learned_score": result.learned_score,
    }
    # One row per lead; the worker and a first page view may score the same lead at once.
    ls = await db.scalar(
        insert(LeadScore)
        .values(tenant_id=tenant_id, lead_id=lead_id, **values)
        .on_conflict_do_update(
            constraint="uq_crm_lead_scores_tenant_lead",
            set_={**values, "updated_at": now},
        )
        .returning(LeadScore)
        .execution_options(populate_existing=True)
    )
    assert ls is not None
    return ls


async def score_many(
    db: AsyncSession,
    tenant_id: int,
    lead_ids: list[int],
    resolver: Resolver | None = None,
    now: datetime | None = None,
) -> dict[int, Scored]:
    """Scores these leads (without storing): each with its own CRM's model."""
    now = now or datetime.now(UTC)
    resolver = resolver or await Resolver.load(db, tenant_id)
    facts = await gather(db, tenant_id, lead_ids, now=now)
    names = await custom_labels(db, tenant_id)
    return {
        lead_id: score_facts(resolver.for_crm(f.crm_id), f, now, names)
        for lead_id, f in facts.items()
    }


async def calculate_lead_score(
    db: AsyncSession,
    tenant_id: int,
    lead_id: int,
) -> schemas.LeadScoreOut:
    now = datetime.now(UTC)
    scored = await score_many(db, tenant_id, [lead_id], now=now)
    if lead_id not in scored:
        raise ApiError("lead_not_found", "Lead not found", 404)
    return _out(await store(db, tenant_id, lead_id, scored[lead_id], now))


async def get_lead_score(
    db: AsyncSession,
    tenant_id: int,
    lead_id: int,
) -> schemas.LeadScoreOut:
    ls = await db.scalar(
        select(LeadScore).where(LeadScore.tenant_id == tenant_id, LeadScore.lead_id == lead_id)
    )
    if not ls:
        return await calculate_lead_score(db, tenant_id, lead_id)
    return _out(ls)


async def stored_scores(
    db: AsyncSession, tenant_id: int, lead_ids: list[int]
) -> dict[int, tuple[int, str | None]]:
    """Score and grade by lead, for lists."""
    if not lead_ids:
        return {}
    rows = (
        await db.execute(
            select(LeadScore.lead_id, LeadScore.score, LeadScore.grade).where(
                LeadScore.tenant_id == tenant_id, LeadScore.lead_id.in_(lead_ids)
            )
        )
    ).all()
    return {int(lead_id): (int(score), grade) for lead_id, score, grade in rows}


async def lead_exists(db: AsyncSession, tenant_id: int, lead_id: int) -> bool:
    return (
        await db.scalar(select(Lead.id).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
    ) is not None
