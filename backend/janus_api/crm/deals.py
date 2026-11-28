"""The first pipeline shares a lead's contact and ownership; one deal per lead."""

from datetime import datetime
from typing import cast

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.models import AuditLog
from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.business.service import enqueue_event
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import crm_access, crm_workspace, schemas
from janus_api.crm.models import Contact, Deal, DealHistory, Lead
from janus_api.crm.service import set_lost, visible_owners


FORECAST_CATEGORY_FROM_STAGE: dict[str, str] = {
    "new": "pipeline",
    "qualified": "pipeline",
    "demo": "pipeline",
    "proposal": "best_case",
    "negotiation": "commit",
    "approval": "commit",
    "won": "closed",
    "lost": "omitted",
}


def _record_history(
    db: AsyncSession, tenant_id: int, deal_id: int, user_id: int, field: str,
    old: str | None, new: str | None,
) -> None:
    if old == new:
        return
    db.add(DealHistory(
        tenant_id=tenant_id, deal_id=deal_id, field=field,
        old_value=old, new_value=new, changed_by=user_id,
    ))


def _apply_stage_change(deal: Deal, new_stage: str, when: datetime) -> None:
    """Set won_at/closed_at and forecast_category based on stage transitions."""
    if new_stage == "won":
        deal.won_at = when
        deal.closed_at = when
        deal.lost_at = None
    elif new_stage == "lost":
        deal.closed_at = when
        deal.won_at = None
    else:
        deal.won_at = None
        deal.closed_at = None
    if not deal.forecast_category_locked:
        deal.forecast_category = FORECAST_CATEGORY_FROM_STAGE.get(new_stage, "pipeline")


async def query_for(
    db: AsyncSession, actor: Actor
) -> Select[tuple[Deal, Lead, Contact, User | None]]:
    tenant_id = actor.session.tenant_id
    scope = await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions)
    query = (
        select(Deal, Lead, Contact, User)
        .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
        .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
        .outerjoin(User, User.id == Lead.owner_id)
    )
    # The same owners and workspaces as every other CRM screen.
    query = query.where(*scope.deals())
    # The owner is outer-joined, so it may be missing.
    return cast(Select[tuple[Deal, Lead, Contact, User | None]], query)


def output(deal: Deal, lead: Lead, contact: Contact, owner: User | None = None) -> schemas.DealOut:
    return schemas.DealOut.model_validate(
        dict(
            id=str(deal.id),
            crmId=str(deal.crm_id),
            leadId=str(lead.id),
            customerId=str(contact.id),
            customerName=contact.name or contact.phone_e164 or contact.email or "Customer",
            company=contact.company,
            phone=contact.phone_e164,
            ownerId=str(deal.owner_id or lead.owner_id) if (deal.owner_id or lead.owner_id) else None,
            ownerName=owner.name if owner else None,
            name=deal.name,
            amount=format(deal.amount, ".2f"),
            stage=deal.stage,
            requirement=lead.requirement or "",
            requirementStatus=lead.requirement_status,
            expectedCloseAt=deal.expected_close_at,
            lostCategory=deal.lost_category,
            lostReason=deal.lost_reason,
            lostAt=deal.lost_at,
            wonAt=deal.won_at,
            closedAt=deal.closed_at,
            dealType=deal.deal_type,
            forecastCategory=deal.forecast_category,
            nextStep=deal.next_step,
            version=deal.version,
            createdAt=deal.created_at,
            updatedAt=deal.updated_at,
        )
    )


async def list_deals(
    db: AsyncSession,
    actor: Actor,
    after_id: int,
    limit: int,
    stage: str | None = None,
    owner_id: int | None = None,
    crm_id: int | None = None,
) -> list[schemas.DealOut]:
    query = (await query_for(db, actor)).where(Deal.id > after_id)
    if crm_id is not None:
        # A workspace this person may not see is "not found".
        await crm_access.crm_scope(
            db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
        )
        query = query.where(Deal.crm_id == crm_id)
    if stage is not None:
        query = query.where(Deal.stage == stage)
    if owner_id is not None:
        query = query.where(Lead.owner_id == owner_id)
    query = query.order_by(Deal.id).limit(limit)
    return [output(*row) for row in (await db.execute(query)).all()]


async def get(
    db: AsyncSession, actor: Actor, deal_id: int, *, lock: bool = False
) -> tuple[Deal, Lead, Contact, User | None]:
    query = (await query_for(db, actor)).where(Deal.id == deal_id)
    if lock:
        query = query.with_for_update(of=Deal)
    row = (await db.execute(query)).first()
    if row is None:
        raise ApiError("not_found", "Deal not found.", 404)
    return row[0], row[1], row[2], row[3]


async def create(
    db: AsyncSession, actor: Actor, lead_id: int, data: schemas.DealValues
) -> schemas.DealOut:
    tenant_id = actor.session.tenant_id
    owners = await visible_owners(db, tenant_id, actor.user.id, actor.permissions)
    query = select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id)
    if owners is not None:
        query = query.where(Lead.owner_id.in_(owners))
    # Serializes duplicate creation requests for the same lead, including lost HTTP responses.
    lead = await db.scalar(query.with_for_update())
    if lead is None:
        raise ApiError("not_found", "Lead not found.", 404)
    contact = await db.get(Contact, lead.contact_id)
    assert contact is not None
    deal = await db.scalar(select(Deal).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead_id))
    if deal is not None:
        owner = await db.get(User, lead.owner_id) if lead.owner_id else None
        return output(deal, lead, contact, owner)
    await crm_workspace.check_deal_stage(db, tenant_id, lead.crm_id, data.stage)
    ts = now()
    deal = Deal(
        tenant_id=tenant_id,
        crm_id=lead.crm_id,
        lead_id=lead_id,
        name=data.name,
        amount=data.amount,
        stage=data.stage,
        expected_close_at=data.expectedCloseAt,
        owner_id=lead.owner_id,
    )
    _apply_stage_change(deal, data.stage, ts)
    db.add(deal)
    old_lead_stage = lead.stage
    lead.stage, lead.last_activity_at = "converted", ts
    set_lost(deal, data.stage, data.lostCategory, data.lostReason, ts)
    await db.flush()
    record(
        db,
        "deal.created",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "deal_id": deal.id,
            "lead_id": lead_id,
            "stage": deal.stage,
            "name": deal.name,
            "expected_close_at": str(deal.expected_close_at or ""),
            "lost_category": deal.lost_category or "",
            "lost_reason": deal.lost_reason,
            "amount": format(deal.amount, ".2f"),
        },
    )
    record(
        db,
        "lead.updated",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "lead_id": lead_id,
            "from_stage": old_lead_stage,
            "to_stage": "converted",
        },
    )
    owner = await db.get(User, lead.owner_id) if lead.owner_id else None
    return output(deal, lead, contact, owner)


async def update(
    db: AsyncSession, actor: Actor, deal_id: int, data: schemas.DealUpdate
) -> schemas.DealOut:
    deal, lead, contact, owner = await get(db, actor, deal_id, lock=True)
    if deal.version != data.version:
        raise ApiError("stale_deal", "This deal changed. Refresh it before saving again.", 409)
    before = (
        deal.name,
        deal.amount,
        deal.stage,
        deal.expected_close_at,
        deal.lost_category,
        deal.lost_reason,
    )
    after = (
        data.name,
        data.amount,
        data.stage,
        data.expectedCloseAt,
        data.lostCategory,
        data.lostReason,
    )
    if before == after:
        return output(deal, lead, contact, owner)
    if data.stage != deal.stage:
        await crm_workspace.check_deal_stage(
            db, actor.session.tenant_id, deal.crm_id, data.stage
        )
    old_stage = deal.stage
    old_name = deal.name
    old_amount = format(deal.amount, ".2f")
    old_close = str(deal.expected_close_at or "")
    tenant_id = actor.session.tenant_id
    user_id = actor.user.id
    ts = now()

    deal.name, deal.amount, deal.stage, deal.expected_close_at = after[:4]
    deal.version += 1
    deal.updated_at = lead.last_activity_at = ts
    set_lost(deal, data.stage, data.lostCategory, data.lostReason, ts)
    if deal.stage in ("won", "lost"):
        lead.next_follow_up_on = None

    stage_changed = old_stage != deal.stage
    if stage_changed:
        _apply_stage_change(deal, deal.stage, ts)
        _record_history(db, tenant_id, deal.id, user_id, "stage", old_stage, deal.stage)

    new_amount = format(deal.amount, ".2f")
    if old_amount != new_amount:
        _record_history(db, tenant_id, deal.id, user_id, "amount", old_amount, new_amount)

    new_close = str(deal.expected_close_at or "")
    if old_close != new_close:
        _record_history(db, tenant_id, deal.id, user_id, "close_date", old_close, new_close)

    if old_name != deal.name:
        _record_history(db, tenant_id, deal.id, user_id, "name", old_name, deal.name)

    changes: dict[str, str | int | bool] = {
        "deal_id": deal.id,
        "version": deal.version,
    }
    if stage_changed:
        changes["from_stage"] = old_stage
        changes["to_stage"] = deal.stage
    if old_name != deal.name:
        changes["from_name"] = old_name
        changes["to_name"] = deal.name
    if old_amount != new_amount:
        changes["from_amount"] = old_amount
        changes["to_amount"] = new_amount
    if old_close != new_close:
        changes["from_expected_close_at"] = old_close
        changes["to_expected_close_at"] = new_close
    if deal.lost_category:
        changes["lost_category"] = deal.lost_category
    if deal.lost_reason:
        changes["lost_reason"] = deal.lost_reason

    record(db, "deal.updated", user_id=user_id, tenant_id=tenant_id, details=changes)

    if stage_changed:
        record(db, "deal.stage_changed", user_id=user_id, tenant_id=tenant_id,
               details={"deal_id": deal.id, "from": old_stage, "to": deal.stage})
        if deal.stage == "won":
            record(db, "deal.won", user_id=user_id, tenant_id=tenant_id,
                   details={"deal_id": deal.id, "amount": new_amount})
        elif deal.stage == "lost":
            record(db, "deal.lost", user_id=user_id, tenant_id=tenant_id,
                   details={"deal_id": deal.id, "reason": deal.lost_category or ""})
        elif old_stage in ("won", "lost"):
            record(db, "deal.reopened", user_id=user_id, tenant_id=tenant_id,
                   details={"deal_id": deal.id, "from": old_stage})

    if old_close != new_close:
        record(db, "deal.close_date_changed", user_id=user_id, tenant_id=tenant_id,
               details={"deal_id": deal.id, "from": old_close, "to": new_close})

    if old_amount != new_amount:
        record(db, "deal.amount_changed", user_id=user_id, tenant_id=tenant_id,
               details={"deal_id": deal.id, "from": old_amount, "to": new_amount})

    await db.flush()

    if stage_changed:
        await enqueue_event(db, tenant_id, "deal_stage_changed", {"deal_id": deal.id})
        if deal.stage == "won":
            await enqueue_event(db, tenant_id, "deal_won", {"deal_id": deal.id})
        elif deal.stage == "lost":
            await enqueue_event(db, tenant_id, "deal_lost", {"deal_id": deal.id})
        elif old_stage in ("won", "lost"):
            await enqueue_event(db, tenant_id, "deal_reopened", {"deal_id": deal.id})

    return output(deal, lead, contact, owner)


async def events(
    db: AsyncSession, actor: Actor, deal_id: int, before_id: int | None, limit: int
) -> list[schemas.DealEvent]:
    await get(db, actor, deal_id)
    query = (
        select(AuditLog, User.name)
        .outerjoin(User, User.id == AuditLog.user_id)
        .where(
            AuditLog.tenant_id == actor.session.tenant_id,
            AuditLog.action.in_([
                "deal.created", "deal.updated", "deal.stage_changed",
                "deal.won", "deal.lost", "deal.reopened",
                "deal.close_date_changed", "deal.amount_changed",
            ]),
            AuditLog.details["deal_id"].astext == str(deal_id),
        )
    )
    if before_id:
        query = query.where(AuditLog.id < before_id)
    rows = (await db.execute(query.order_by(AuditLog.id.desc()).limit(limit))).all()
    return [
        schemas.DealEvent(
            id=str(row.id),
            action=row.action,
            userId=str(row.user_id) if row.user_id else None,
            userName=user_name,
            details={
                key: str(value) if key in {"deal_id", "lead_id"} else value
                for key, value in row.details.items()
            },
            createdAt=row.created_at,
        )
        for row, user_name in rows
    ]
