"""The first pipeline shares a lead's contact and ownership; one deal per lead."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

from sqlalchemy import Select, and_, exists, false, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.models import AuditLog
from janus_api.audit.service import customer_named, record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.business.service import enqueue_event
from janus_api.core import paging
from janus_api.core.errors import ApiError
from janus_api.core.phones import phone_like
from janus_api.core.security import now
from janus_api.crm import background, crm_access, crm_workspace, schemas
from janus_api.crm.analytics import split_value
from janus_api.crm.field_security import (
    current,
    kept_in_new,
    kept_text,
    safe_sort,
    searchable,
    text_like,
)
from janus_api.crm.models import Activity, Contact, Deal, DealHistory, DealItem, DealSplit, Lead
from janus_api.crm.service import set_lost

IST = ZoneInfo("Asia/Kolkata")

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
    db: AsyncSession,
    tenant_id: int,
    deal_id: int,
    user_id: int,
    field: str,
    old: str | None,
    new: str | None,
) -> None:
    if old == new:
        return
    db.add(
        DealHistory(
            tenant_id=tenant_id,
            deal_id=deal_id,
            field=field,
            old_value=old,
            new_value=new,
            changed_by=user_id,
        )
    )


def set_amount(
    db: AsyncSession, deal: Deal, user_id: int, amount: Decimal, reason: str, when: datetime
) -> bool:
    """Move the deal's value, as a new version with its history; False when it did not change."""
    old, new = format(deal.amount, ".2f"), format(amount, ".2f")
    if old == new:
        return False
    deal.amount = amount
    deal.version += 1
    deal.updated_at = when
    _record_history(db, deal.tenant_id, deal.id, user_id, "amount", old, new)
    record(
        db,
        "deal.amount_changed",
        user_id=user_id,
        tenant_id=deal.tenant_id,
        details={"deal_id": deal.id, "from": old, "to": new, "reason": reason},
    )
    return True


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
            ownerId=str(deal.owner_id or lead.owner_id)
            if (deal.owner_id or lead.owner_id)
            else None,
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
            forecastCategoryLocked=deal.forecast_category_locked,
            nextStep=deal.next_step,
            version=deal.version,
            createdAt=deal.created_at,
            updatedAt=deal.updated_at,
        )
    )


QUIET_DAYS = 14  # the same as "deals going quiet" in Notifications and the CRM assistant
DEAL_SORTS = ("updated", "newest", "oldest", "close", "amount")


@dataclass(frozen=True)
class DealFilters:
    """What a deal list or board is narrowed to; the same for the page, totals and export."""

    search: str | None = None
    stage: str | None = None
    owner_id: int | None = None
    unassigned: bool = False
    crm_id: int | None = None
    # open | won | lost
    status: str | None = None
    # Open and either past its close date or with nothing done for QUIET_DAYS days.
    stale: bool = False
    # overdue | this_month | next_30
    closing: str | None = None
    # Won between these India days, both included (the Advisor's "won this period").
    won_from: date | None = None
    won_to: date | None = None
    # Won with no invoice raised against it in Finance.
    uninvoiced: bool = False


def _owner_col() -> Any:
    return func.coalesce(Deal.owner_id, Lead.owner_id)


def _deal_where(f: DealFilters, today: date, at: datetime) -> list[Any]:
    where: list[Any] = []
    if f.crm_id is not None:
        where.append(Deal.crm_id == f.crm_id)
    if f.stage is not None:
        where.append(Deal.stage == f.stage)
    if f.owner_id is not None:
        where.append(_owner_col() == f.owner_id)
    if f.unassigned:
        where.append(_owner_col().is_(None))
    if f.status == "open" or f.stale or f.closing in ("overdue", "this_month", "next_30"):
        where.append(Deal.stage.not_in(("won", "lost")))
    if f.status in ("won", "lost"):
        where.append(Deal.stage == f.status)
    if f.won_from is not None:
        where.append(Deal.won_at >= datetime.combine(f.won_from, datetime.min.time(), IST))
    if f.won_to is not None:
        where.append(
            Deal.won_at < datetime.combine(f.won_to + timedelta(days=1), datetime.min.time(), IST)
        )
    if f.closing == "overdue":
        where.append(Deal.expected_close_at < today)
    elif f.closing == "this_month":
        first = today.replace(day=1)
        nxt = (first + timedelta(days=32)).replace(day=1)
        where.append(Deal.expected_close_at >= first)
        where.append(Deal.expected_close_at < nxt)
    elif f.closing == "next_30":
        where.append(Deal.expected_close_at >= today)
        where.append(Deal.expected_close_at <= today + timedelta(days=30))
    if f.stale:
        since = at - timedelta(days=QUIET_DAYS)
        touched = exists(
            select(Activity.id).where(
                Activity.tenant_id == Deal.tenant_id,
                or_(Activity.deal_id == Deal.id, Activity.lead_id == Deal.lead_id),
                or_(Activity.completed_at >= since, Activity.created_at >= since),
            )
        )
        where.append(or_(Deal.expected_close_at < today, and_(Deal.updated_at < since, ~touched)))
    if f.search:
        pattern = f"%{f.search}%"
        where.append(
            text_like(Deal.name, pattern)
            | text_like(Contact.name, pattern)
            | text_like(Contact.company, pattern)
            | (Contact.phone_e164.ilike(phone_like(f.search)) if searchable("phone") else false())
            | (Contact.email.ilike(pattern) if searchable("email") else false())
        )
    return where


async def filtered(
    db: AsyncSession, actor: Actor, f: DealFilters
) -> Select[tuple[Deal, Lead, Contact, User | None]]:
    if f.crm_id is not None:
        # A workspace this person may not see is "not found".
        await crm_access.crm_scope(
            db, actor.session.tenant_id, actor.user.id, actor.permissions, f.crm_id
        )
    at = now()
    query = (await query_for(db, actor)).where(*_deal_where(f, at.astimezone(IST).date(), at))
    if f.uninvoiced:
        from janus_api.finance.overview import deal_invoiced

        query = query.where(Deal.stage == "won", ~deal_invoiced(actor.session.tenant_id, Deal.id))
    return query


def _deal_sort(sort: str | None) -> list[paging.SortKey]:
    """Recently changed first by default, so today's work is on the first page. By value only
    when the asker may see it (field access): otherwise the order would tell it."""
    sort = safe_sort(sort)
    if sort == "newest":
        return [paging.SortKey(Deal.id, descending=True)]
    if sort == "oldest":
        return [paging.SortKey(Deal.id)]
    if sort == "close":
        return [paging.SortKey(Deal.expected_close_at), paging.SortKey(Deal.id)]
    if sort == "amount":
        return [paging.SortKey(Deal.amount, descending=True), paging.SortKey(Deal.id)]
    return [
        paging.SortKey(Deal.updated_at, descending=True),
        paging.SortKey(Deal.id, descending=True),
    ]


async def list_deals(
    db: AsyncSession,
    actor: Actor,
    after_id: int,
    limit: int,
    stage: str | None = None,
    owner_id: int | None = None,
    crm_id: int | None = None,
    *,
    filters: DealFilters | None = None,
    sort: str | None = None,
) -> list[schemas.DealOut]:
    f = filters or DealFilters(stage=stage, owner_id=owner_id, crm_id=crm_id)
    query = await filtered(db, actor, f)
    keys = _deal_sort(sort)
    if after_id:
        anchor = (
            await db.execute(
                select(*[k.column for k in keys]).where(
                    Deal.tenant_id == actor.session.tenant_id, Deal.id == after_id
                )
            )
        ).first()
        if anchor is None:
            raise paging.missing_anchor()
        query = query.where(paging.after(keys, list(anchor)))
    query = query.order_by(*paging.order_by(keys)).limit(limit)
    return [output(*row) for row in (await db.execute(query)).all()]


async def count_deals(db: AsyncSession, actor: Actor, f: DealFilters) -> int:
    query = await filtered(db, actor, f)
    ids = query.with_only_columns(Deal.id).subquery()
    return int(await db.scalar(select(func.count()).select_from(ids)) or 0)


async def board(db: AsyncSession, actor: Actor, f: DealFilters) -> list[schemas.DealStageTotal]:
    """How many deals and how much money in each stage, over every deal that matches — not
    just the cards on screen."""
    query = await filtered(db, actor, f)
    sub = query.with_only_columns(Deal.stage, Deal.amount, Deal.owner_id).subquery()
    pool = sub.c.owner_id.is_(None)
    rows = (
        await db.execute(
            select(
                sub.c.stage,
                func.count(),
                func.coalesce(func.sum(sub.c.amount), 0),
                func.count().filter(pool),
                func.coalesce(func.sum(sub.c.amount).filter(pool), 0),
            ).group_by(sub.c.stage)
        )
    ).all()
    return [
        schemas.DealStageTotal(
            stage=stage,
            count=int(n),
            amount=format(total, ".2f"),
            unassignedCount=int(pool_n),
            unassignedAmount=format(pool_total, ".2f"),
        )
        for stage, n, total, pool_n, pool_total in rows
    ]


async def bulk(db: AsyncSession, actor: Actor, data: schemas.DealBulkIn) -> schemas.DealBulkOut:
    """Change many deals at once: each goes through the same checks as changing it alone, and
    one that cannot be changed is reported, not silently skipped."""
    changed: list[str] = []
    failed: list[schemas.DealBulkFailure] = []
    for deal_id in dict.fromkeys(data.ids):
        try:
            async with db.begin_nested():
                if data.action == "owner":
                    if not {"leads:assign", "*"} & set(actor.permissions):
                        raise ApiError(
                            "forbidden", "Only managers hand deals to someone else.", 403
                        )
                    await change_owner(
                        db, actor, int(deal_id), schemas.DealOwnerIn(ownerId=data.ownerId)
                    )
                else:
                    deal, _lead, _contact, _owner = await get(db, actor, int(deal_id))
                    values = schemas.DealUpdate(
                        version=deal.version,
                        name=deal.name,
                        amount=deal.amount,
                        stage=data.stage if data.action == "stage" and data.stage else deal.stage,
                        expectedCloseAt=(
                            data.expectedCloseAt
                            if data.action == "close_date"
                            else deal.expected_close_at
                        ),
                        lostCategory=(
                            data.lostCategory if data.action == "stage" else deal.lost_category
                        ),
                        lostReason=(
                            data.lostReason if data.action == "stage" else deal.lost_reason
                        ),
                    )
                    await update(db, actor, int(deal_id), values)
            changed.append(deal_id)
        except ApiError as error:
            failed.append(schemas.DealBulkFailure(id=deal_id, reason=error.message))
        except ValueError as error:
            failed.append(schemas.DealBulkFailure(id=deal_id, reason=str(error)))
    return schemas.DealBulkOut(changed=len(changed), failed=failed)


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
    # The lead's workspace must be one this person may use, as on every read; within it, only
    # leads they own or oversee become deals (an unassigned one is claimed first).
    scope = await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions)
    query = select(Lead).where(
        Lead.tenant_id == tenant_id, Lead.id == lead_id, *scope.workspace(Lead.crm_id)
    )
    if scope.owners is not None:
        query = query.where(Lead.owner_id.in_(scope.owners))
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
    # The form prefills the name with the customer's as this person reads it, hidden phone
    # included: the deal takes the stored name.
    name = kept_in_new("name", data.name, [contact.name, contact.company], current().hidden)
    deal = Deal(
        tenant_id=tenant_id,
        crm_id=lead.crm_id,
        lead_id=lead_id,
        name=name,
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
    from janus_api.crm.activities import lead_converted

    await lead_converted(db, tenant_id, lead_id, deal.id, by=actor.user.id)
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
    await background.rescore_later(db, tenant_id, lead_id)
    owner = await db.get(User, lead.owner_id) if lead.owner_id else None
    return output(deal, lead, contact, owner)


async def update(
    db: AsyncSession,
    actor: Actor,
    deal_id: int,
    data: schemas.DealUpdate,
    *,
    amount_from_quote: str | None = None,
) -> schemas.DealOut:
    deal, lead, contact, owner = await get(db, actor, deal_id, lock=True)
    _may_forecast(actor, deal, data)
    await apply_update(
        db,
        actor.session.tenant_id,
        actor.user.id,
        deal,
        lead,
        data,
        amount_from_quote=amount_from_quote,
    )
    return output(deal, lead, contact, owner)


def _may_forecast(actor: Actor, deal: Deal, data: schemas.DealUpdate) -> None:
    """Choosing a deal's forecast category is submitting a forecast: on one's own deal with
    forecast:submit, on someone else's with forecast:adjust. Sending the category as it is
    changes nothing and needs neither."""
    wanted = data.forecastCategory if "forecastCategory" in data.model_fields_set else None
    now_is = deal.forecast_category if deal.forecast_category_locked else "auto"
    if not wanted or wanted == now_is:
        return
    needed = "forecast:submit" if deal.owner_id == actor.user.id else "forecast:adjust"
    if needed not in actor.permissions:
        raise ApiError(
            "forbidden",
            "Your role can't change the forecast category of "
            + ("your deals." if needed == "forecast:submit" else "other people's deals."),
            403,
        )


async def apply_update(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    deal: Deal,
    lead: Lead,
    data: schemas.DealUpdate,
    *,
    amount_from_quote: str | None = None,
) -> bool:
    """Change a deal the caller has already found and locked, as `user_id`: its history, audit,
    follow-ups closed when it is decided, and the workflows its stage change starts. The deal
    screen and a workflow's Update the deal step both change deals here. False: nothing changed."""
    if deal.version != data.version:
        raise ApiError("stale_deal", "This deal changed. Refresh it before saving again.", 409)
    if data.amount is None:
        data.amount = deal.amount
    if not amount_from_quote and format(data.amount, ".2f") != format(deal.amount, ".2f"):
        has_items = await db.scalar(
            select(DealItem.id)
            .where(DealItem.tenant_id == deal.tenant_id, DealItem.deal_id == deal.id)
            .limit(1)
        )
        if has_items is not None:
            raise ApiError(
                "amount_from_items",
                "This deal's value comes from its pricing. Change the pricing lines to change it.",
                422,
            )
    # Text sent back as shown is the stored text (`kept_text`), so it is no change.
    hidden = current().hidden
    data.name = kept_text("name", data.name, deal.name, hidden)
    data.lostReason = kept_text("lost_reason", data.lostReason, deal.lost_reason, hidden)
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
    sent = data.model_fields_set
    details_before = (
        deal.deal_type,
        deal.next_step,
        deal.forecast_category,
        deal.forecast_category_locked,
    )
    if "dealType" in sent and data.dealType:
        deal.deal_type = data.dealType
    if "nextStep" in sent:
        deal.next_step = (data.nextStep or "").strip() or None
    if "forecastCategory" in sent and data.forecastCategory:
        if data.forecastCategory == "auto":
            # Unlocked, the category already follows the stage (a stage move sets it below), so
            # only unlocking is the person's own change of details.
            if deal.forecast_category_locked:
                deal.forecast_category_locked = False
                deal.forecast_category = FORECAST_CATEGORY_FROM_STAGE.get(data.stage, "pipeline")
        else:
            deal.forecast_category, deal.forecast_category_locked = data.forecastCategory, True
    details_after = (
        deal.deal_type,
        deal.next_step,
        deal.forecast_category,
        deal.forecast_category_locked,
    )
    details_changed = details_before != details_after
    if details_changed:
        uid, tid = user_id, tenant_id
        for field, i in (("deal_type", 0), ("next_step", 1), ("forecast_category", 2)):
            old_v, new_v = details_before[i], details_after[i]
            _record_history(
                db,
                tid,
                deal.id,
                uid,
                field,
                str(old_v) if old_v else None,
                str(new_v) if new_v else None,
            )
        record(
            db,
            "deal.details_changed",
            user_id=uid,
            tenant_id=tid,
            details={
                "deal_id": deal.id,
                "deal_type": deal.deal_type,
                "next_step": deal.next_step or "",
                "forecast_category": deal.forecast_category,
            },
        )
    if before == after:
        if details_changed:
            deal.version += 1
            deal.updated_at = now()
            await db.flush()
        return details_changed
    if data.stage != deal.stage:
        await crm_workspace.check_deal_stage(db, tenant_id, deal.crm_id, data.stage)
    if deal.stage == "won" and data.stage != "won":
        # Reopening a deal won from a quote cancels that quote (or is refused once invoiced).
        from janus_api.crm.quotes import on_deal_reopened

        await on_deal_reopened(db, deal.tenant_id, deal.id, user_id)
    old_stage = deal.stage
    old_name = deal.name
    old_amount = format(deal.amount, ".2f")
    old_close = str(deal.expected_close_at or "")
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
        if deal.stage in ("won", "lost"):
            # A decided deal has no next step and nobody should be reminded to chase it.
            if deal.next_step:
                _record_history(db, tenant_id, deal.id, user_id, "next_step", deal.next_step, None)
                deal.next_step = None
            from janus_api.crm.activities import close_follow_ups

            await close_follow_ups(
                db,
                tenant_id,
                lead_id=lead.id,
                deal_id=deal.id,
                why=f"Deal {deal.stage}.",
                by=user_id,
            )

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
        if amount_from_quote:
            # Said on the deal's timeline: the value is now the accepted quote's, before GST.
            changes["amount_from_quote"] = amount_from_quote
    if old_close != new_close:
        changes["from_expected_close_at"] = old_close
        changes["to_expected_close_at"] = new_close
    if deal.lost_category:
        changes["lost_category"] = deal.lost_category
    if deal.lost_reason:
        changes["lost_reason"] = deal.lost_reason

    record(db, "deal.updated", user_id=user_id, tenant_id=tenant_id, details=changes)

    if stage_changed:
        record(
            db,
            "deal.stage_changed",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"deal_id": deal.id, "from": old_stage, "to": deal.stage},
        )
        if deal.stage == "won":
            record(
                db,
                "deal.won",
                user_id=user_id,
                tenant_id=tenant_id,
                details={"deal_id": deal.id, "amount": new_amount},
            )
        elif deal.stage == "lost":
            record(
                db,
                "deal.lost",
                user_id=user_id,
                tenant_id=tenant_id,
                details={"deal_id": deal.id, "reason": deal.lost_category or ""},
            )
        elif old_stage in ("won", "lost"):
            record(
                db,
                "deal.reopened",
                user_id=user_id,
                tenant_id=tenant_id,
                details={"deal_id": deal.id, "from": old_stage},
            )

    if old_close != new_close:
        record(
            db,
            "deal.close_date_changed",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"deal_id": deal.id, "from": old_close, "to": new_close},
        )

    if old_amount != new_amount:
        record(
            db,
            "deal.amount_changed",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"deal_id": deal.id, "from": old_amount, "to": new_amount},
        )

    await db.flush()

    if stage_changed:
        await enqueue_event(
            db,
            tenant_id,
            "deal_stage_changed",
            {"deal_id": deal.id},
            change={"from": old_stage, "to": deal.stage},
        )
        if deal.stage == "won":
            await enqueue_event(db, tenant_id, "deal_won", {"deal_id": deal.id})
        elif deal.stage == "lost":
            await enqueue_event(db, tenant_id, "deal_lost", {"deal_id": deal.id})
        elif old_stage in ("won", "lost"):
            await enqueue_event(db, tenant_id, "deal_reopened", {"deal_id": deal.id})
        await background.rescore_later(db, tenant_id, deal.lead_id)

    return True


async def billing(db: AsyncSession, actor: Actor, deal_id: int) -> schemas.DealBillingOut:
    """Whether a won deal is invoiced, or waiting in Finance's list of deals to invoice
    (`overview.deals_to_invoice`, the same rule)."""
    from janus_api.business.models import BusinessWorkspace
    from janus_api.finance.overview import deal_invoice

    tenant_id = actor.session.tenant_id
    deal, *_ = await get(db, actor, deal_id)
    status = await db.scalar(
        select(BusinessWorkspace.status).where(
            BusinessWorkspace.tenant_id == tenant_id,
            BusinessWorkspace.workspace_type == "finance_accounting",
        )
    )
    finance_on = status == "active"
    number = await deal_invoice(db, tenant_id, deal.id)
    return schemas.DealBillingOut(
        financeOn=finance_on,
        invoiceNumber=number,
        waiting=finance_on and deal.stage == "won" and number is None,
    )


async def events(
    db: AsyncSession, actor: Actor, deal_id: int, before_id: int | None, limit: int
) -> list[schemas.DealEvent]:
    await get(db, actor, deal_id)
    query = (
        select(AuditLog, User.name)
        .outerjoin(User, User.id == AuditLog.user_id)
        .where(
            AuditLog.tenant_id == actor.session.tenant_id,
            AuditLog.action.in_(
                [
                    "deal.created",
                    "deal.updated",
                    "deal.stage_changed",
                    "deal.won",
                    "deal.lost",
                    "deal.reopened",
                    "deal.close_date_changed",
                    "deal.amount_changed",
                    "deal.details_changed",
                    "deal.owner_changed",
                    "deal.splits_changed",
                    # Follow-ups Janus withdrew when the deal was decided, named on its history.
                    "activity.withdrawn",
                    "quote.created",
                    "quote.status_changed",
                    "quote.revised",
                    "quote.hsn_corrected",
                    "quote.approval_requested",
                    "quote.approved",
                    "quote.approval_rejected",
                ]
            ),
            AuditLog.details["deal_id"].astext == str(deal_id),
        )
    )
    if before_id:
        query = query.where(AuditLog.id < before_id)
    # Every row, so pages follow on by id; the deal page says the rows of one change as one.
    rows = (await db.execute(query.order_by(AuditLog.id.desc()).limit(limit))).all()
    return [
        schemas.DealEvent(
            id=str(row.id),
            action=row.action,
            userId=str(row.user_id) if row.user_id else None,
            userName=user_name or customer_named(row.details),
            details={
                key: str(value) if key in {"deal_id", "lead_id"} else value
                for key, value in row.details.items()
            },
            createdAt=row.created_at,
        )
        for row, user_name in rows
    ]


async def change_owner(
    db: AsyncSession, actor: Actor, deal_id: int, data: schemas.DealOwnerIn
) -> schemas.DealOut:
    """Hand the deal to someone else. The deal follows its lead, so the lead, the deal and their
    open follow-ups move together, exactly as when the lead is reassigned."""
    from janus_api.crm.service import assign_leads

    deal, lead, _contact, _owner = await get(db, actor, deal_id, lock=True)
    old_owner = deal.owner_id or lead.owner_id
    new_owner = int(data.ownerId) if data.ownerId else None
    if old_owner == new_owner:
        return output(*await get(db, actor, deal_id))
    await assign_leads(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        schemas.AssignIn(leadIds=[str(lead.id)], ownerId=data.ownerId),
    )
    await owner_changed(db, deal, actor.user.id, old_owner, new_owner)
    await db.flush()
    # The owner is joined from the lead; read again so the answer shows the new one.
    db.expire(lead)
    return output(*await get(db, actor, deal_id))


async def owner_changed(
    db: AsyncSession, deal: Deal, user_id: int, old_owner: int | None, new_owner: int | None
) -> None:
    """What a deal keeps when it changes hands, after its lead has moved: a new version, credit
    splits cleared, its history and audit. Shared by the deal screen and workflows."""
    deal.version += 1
    deal.updated_at = now()
    # Credit was agreed with the old owner; the new owner starts with all of it.
    split_rows = (
        await db.scalars(
            select(DealSplit).where(
                DealSplit.tenant_id == deal.tenant_id, DealSplit.deal_id == deal.id
            )
        )
    ).all()
    for split in split_rows:
        await db.delete(split)
    if split_rows:
        record(
            db,
            "deal.splits_changed",
            user_id=user_id,
            tenant_id=deal.tenant_id,
            details={"deal_id": deal.id, "from": "split", "to": "all to the new owner"},
        )
    _record_history(
        db,
        deal.tenant_id,
        deal.id,
        user_id,
        "owner",
        str(old_owner) if old_owner else None,
        str(new_owner) if new_owner else None,
    )
    record(
        db,
        "deal.owner_changed",
        user_id=user_id,
        tenant_id=deal.tenant_id,
        details={"deal_id": deal.id, "from": old_owner or "", "to": new_owner or ""},
    )


async def splits(db: AsyncSession, actor: Actor, deal_id: int) -> list[schemas.SplitOut]:
    deal, lead, _c, owner = await get(db, actor, deal_id)
    rows = (
        await db.execute(
            select(DealSplit, User.name, split_value(literal(deal.amount)))
            .join(User, User.id == DealSplit.user_id)
            .where(DealSplit.tenant_id == deal.tenant_id, DealSplit.deal_id == deal.id)
            .order_by(DealSplit.share_pct.desc(), DealSplit.id)
        )
    ).all()
    if not rows:
        # No split: the whole deal is the owner's.
        owner_id = deal.owner_id or lead.owner_id
        if owner_id is None:
            return []
        return [
            schemas.SplitOut(
                userId=str(owner_id),
                name=owner.name if owner else "",
                sharePct="100.00",
                amount=format(deal.amount, ".2f"),
            )
        ]
    return [
        schemas.SplitOut(
            userId=str(split.user_id),
            name=name,
            sharePct=format(split.share_pct, ".2f"),
            amount=format(amount, ".2f"),
        )
        for split, name, amount in rows
    ]


async def set_splits(
    db: AsyncSession, actor: Actor, deal_id: int, data: schemas.SplitsIn
) -> list[schemas.SplitOut]:
    """Replace who gets credit. Shares add up to 100, each person once, each an active member;
    the deal's owner always keeps a share."""
    from janus_api.org import overview as org

    deal, lead, _c, _o = await get(db, actor, deal_id, lock=True)
    tenant_id = actor.session.tenant_id
    people = [int(s.userId) for s in data.splits]
    if len(set(people)) != len(people):
        raise ApiError("split_repeated", "Each person can have one share.", 422)
    if data.splits and sum(s.sharePct for s in data.splits) != Decimal(100):
        raise ApiError("split_total", "The shares must add up to 100%.", 422)
    owner_id = deal.owner_id or lead.owner_id
    if data.splits and owner_id is not None and owner_id not in people:
        raise ApiError("split_owner", "The deal's owner must keep a share.", 422)
    for person in people:
        if await org.active_role(db, tenant_id, person) is None:
            raise ApiError(
                "invalid_member", "Choose people who are active members of this company.", 422
            )
    before = await splits(db, actor, deal_id)
    for split in (
        await db.scalars(
            select(DealSplit).where(DealSplit.tenant_id == tenant_id, DealSplit.deal_id == deal.id)
        )
    ).all():
        await db.delete(split)
    await db.flush()
    # A single 100% share to the owner is the same as no split.
    if not (len(data.splits) == 1 and people[0] == owner_id):
        for s in data.splits:
            db.add(
                DealSplit(
                    tenant_id=tenant_id,
                    deal_id=deal.id,
                    user_id=int(s.userId),
                    share_pct=s.sharePct,
                    created_by=actor.user.id,
                )
            )
    await db.flush()
    after = await splits(db, actor, deal_id)
    record(
        db,
        "deal.splits_changed",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "deal_id": deal.id,
            "from": ", ".join(f"{s.name} {s.sharePct}%" for s in before),
            "to": ", ".join(f"{s.name} {s.sharePct}%" for s in after),
        },
    )
    return after
