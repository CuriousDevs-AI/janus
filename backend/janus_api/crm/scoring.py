"""Lead scoring: score 0-100 based on completeness, activity and pipeline progress.

A score is stored and shown as it is; the worker recalculates it when something happens on the
lead (crm/background.py rescore_later) and once a day for open leads, as inactivity counts.
"""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.errors import ApiError
from janus_api.crm import schemas
from janus_api.crm.models import Activity, Deal, Lead, LeadScore

STAGE_SCORES: dict[str, int] = {
    "new": 0,
    "contacted": 5,
    "qualified": 10,
    "demo": 15,
    "proposal": 20,
    "negotiation": 25,
    "approval": 25,
}


async def _compute(db: AsyncSession, tenant_id: int, lead: Lead) -> dict[str, object]:
    factors: dict[str, int] = {}
    score = 0

    if lead.contact_id:
        from janus_api.crm.models import Contact

        contact = await db.get(Contact, lead.contact_id)
        if contact:
            if contact.phone_e164:
                factors["has_phone"] = 10
                score += 10
            if contact.email:
                factors["has_email"] = 10
                score += 10
            if contact.company:
                factors["has_company"] = 5
                score += 5

    activity_count = int(
        await db.scalar(
            select(func.count(Activity.id)).where(
                Activity.tenant_id == tenant_id,
                Activity.lead_id == lead.id,
                Activity.kind != "note",
                Activity.deleted_at.is_(None),
            )
        )
        or 0
    )
    act_points = min(activity_count * 4, 20)
    factors["activities"] = act_points
    score += act_points

    notes_count = int(
        await db.scalar(
            # Notes are crm_activities of kind 'note' (crm/notes.py), counted apart from the rest.
            select(func.count(Activity.id)).where(
                Activity.tenant_id == tenant_id,
                Activity.lead_id == lead.id,
                Activity.kind == "note",
                Activity.deleted_at.is_(None),
            )
        )
        or 0
    )
    note_points = min(notes_count * 5, 15)
    factors["notes"] = note_points
    score += note_points

    days_since = (datetime.now(UTC) - lead.last_activity_at.replace(tzinfo=UTC)).days
    if days_since > 7:
        penalty = min(days_since - 7, 20)
        factors["inactivity_penalty"] = -penalty
        score -= penalty

    deal = await db.scalar(select(Deal).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead.id))
    if deal:
        factors["has_deal"] = 15
        score += 15

    stage_points = STAGE_SCORES.get(lead.stage, 0)
    factors["stage_progress"] = stage_points
    score += stage_points

    return {"score": max(0, min(100, score)), "factors": factors}


async def calculate_lead_score(
    db: AsyncSession,
    tenant_id: int,
    lead_id: int,
) -> schemas.LeadScoreOut:
    lead = await db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
    if not lead:
        raise ApiError("lead_not_found", "Lead not found", 404)

    result = await _compute(db, tenant_id, lead)
    now = datetime.now(UTC)
    # One row per lead; the worker and a first page view may score the same lead at once.
    ls = await db.scalar(
        insert(LeadScore)
        .values(
            tenant_id=tenant_id,
            lead_id=lead_id,
            score=result["score"],
            score_factors=result["factors"],
            calculated_at=now,
        )
        .on_conflict_do_update(
            constraint="uq_crm_lead_scores_tenant_lead",
            set_={
                "score": result["score"],
                "score_factors": result["factors"],
                "calculated_at": now,
                "updated_at": now,
            },
        )
        .returning(LeadScore)
        .execution_options(populate_existing=True)
    )
    assert ls is not None
    return schemas.LeadScoreOut(
        leadId=str(ls.lead_id),
        score=ls.score,
        factors=ls.score_factors,
        calculatedAt=ls.calculated_at,
    )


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
    return schemas.LeadScoreOut(
        leadId=str(ls.lead_id),
        score=ls.score,
        factors=ls.score_factors,
        calculatedAt=ls.calculated_at,
    )
