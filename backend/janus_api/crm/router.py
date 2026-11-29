import os
import re
from datetime import date, datetime, timedelta
from typing import Annotated, Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import select

from janus_api.auth.models import User
from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.crm import (
    account,
    accounts,
    activities,
    attachments,
    contacts_list,
    crm_access,
    crm_workspace,
    custom_fields,
    deal_items,
    deals,
    duplicates,
    email_templates,
    forecasting,
    overview,
    products,
    reports,
    schemas,
    scoring,
    service,
    tags,
    template_service,
    web_forms,
)
from janus_api.crm import (
    template_schemas as tpl_schemas,
)
from janus_api.crm.models import ContactEntry, Lead
from janus_api.crm.record_access import ensure_visible
from janus_api.org.overview import CompanyCalendar, company_calendar

IST = ZoneInfo("Asia/Kolkata")
router = APIRouter(prefix="/v1", tags=["CRM"])
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Writer = Annotated[Actor, Depends(require("leads:write"))]
# Finding and merging duplicates looks across every rep's customers, so it needs company-wide reach.
CompanyWide = Annotated[Actor, Depends(require("leads:read_all"))]
GoalsManager = Annotated[Actor, Depends(require("goals:manage"))]


async def _company_wide_writer(actor: CompanyWide) -> Actor:
    if "leads:write" not in actor.permissions:
        raise ApiError("forbidden", "You cannot change leads.", 403)
    return actor


CompanyWideWriter = Annotated[Actor, Depends(_company_wide_writer)]
Admin = Annotated[Actor, Depends(require("settings:manage"))]
# Owners and managers hand leads to their team.
Assigner = Annotated[Actor, Depends(require("leads:assign"))]
# Company-wide CRM set-up, not a rep's own records:
SourcesManager = Annotated[Actor, Depends(require("sources:manage"))]  # public web forms
TemplatesManager = Annotated[Actor, Depends(require("templates:manage"))]  # shared email templates


async def _pricing_manager(actor: Annotated[Actor, Depends(require("leads:read_own"))]) -> Actor:
    """The catalogue and its prices are set by people who run settings or approve discounts."""
    if not {"settings:manage", "quotes:approve"} & set(actor.permissions):
        raise ApiError(
            "forbidden", "Only managers change the product catalogue and its prices.", 403
        )
    return actor


PricingManager = Annotated[Actor, Depends(_pricing_manager)]
Limit = Annotated[int, Query(ge=1, le=100)]
AfterId = Annotated[int, Query(ge=0, le=2**63 - 1)]


@router.post("/leads/{lead_id}/claim", response_model=schemas.LeadOut)
async def claim_lead(lead_id: Identifier, actor: Writer, db: Db) -> schemas.LeadOut:
    return await service.claim_lead(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, lead_id
    )


@router.get("/leads/summary", response_model=schemas.LeadSummaryOut)
async def lead_summary(actor: Reader, db: Db, crm_id: int | None = None) -> schemas.LeadSummaryOut:
    return await service.lead_summary(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
    )


@router.get("/leads", response_model=list[schemas.LeadOut])
async def leads(
    actor: Reader,
    db: Db,
    response: Response,
    after_id: AfterId = 0,
    limit: Limit = 100,
    q: str | None = None,
    stage: str | None = None,
    source: str | None = None,
    owner_id: int | None = None,
    tag_id: int | None = None,
    crm_id: int | None = None,
    sort: str | None = None,
) -> list[schemas.LeadOut]:
    rows = await service.list_leads(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        after_id,
        limit,
        search=q,
        stage=stage,
        source=source,
        owner_id=owner_id,
        tag_id=tag_id,
        crm_id=crm_id,
        sort=sort,
    )
    response.headers["X-Total-Count"] = str(len(rows))
    return rows


@router.post("/leads", response_model=schemas.LeadOut, status_code=201)
async def create_lead(
    data: schemas.ManualLeadIn,
    actor: Writer,
    db: Db,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=80)],
    crm_id: int | None = None,
) -> schemas.LeadOut:
    lead, created = await service.create_manual_lead(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        data,
        idempotency_key,
        crm_id=crm_id,
    )
    if not created:
        response.status_code = 200
    return lead


@router.get("/leads/filter-options")
async def lead_filter_options(actor: Reader, db: Db, crm_id: int | None = None) -> dict[str, Any]:
    """Distinct stages, sources and owners for filter dropdowns."""
    tid = actor.session.tenant_id
    stage_q = select(Lead.stage).where(Lead.tenant_id == tid).distinct()
    if crm_id is not None:
        stage_q = stage_q.where(Lead.crm_id == crm_id)
    stages = [str(r[0]) for r in (await db.execute(stage_q)).all()]
    src_q = select(Lead.source).where(Lead.tenant_id == tid).distinct()
    if crm_id is not None:
        src_q = src_q.where(Lead.crm_id == crm_id)
    sources_q = [str(r[0]) for r in (await db.execute(src_q)).all()]
    own_q = (
        select(User.id, User.name)
        .select_from(Lead)
        .join(User, User.id == Lead.owner_id)
        .where(Lead.tenant_id == tid, Lead.owner_id.isnot(None))
        .distinct()
    )
    if crm_id is not None:
        own_q = own_q.where(Lead.crm_id == crm_id)
    owner_rows = (await db.execute(own_q)).all()
    return {
        "stages": sorted(stages),
        "sources": sorted(sources_q),
        "owners": [{"id": str(r[0]), "name": r[1]} for r in owner_rows],
    }


@router.get("/leads/{lead_id}", response_model=schemas.LeadOut)
async def lead(lead_id: Identifier, actor: Reader, db: Db) -> schemas.LeadOut:
    return await service.get_lead(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, lead_id
    )


@router.patch("/leads/{lead_id}", response_model=schemas.LeadOut)
async def update_lead(
    lead_id: Identifier,
    data: schemas.LeadUpdate,
    actor: Writer,
    db: Db,
) -> schemas.LeadOut:
    return await service.update_lead(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        lead_id,
        data,
    )


@router.get("/leads/{lead_id}/notes", response_model=list[schemas.NoteOut])
async def lead_notes(
    lead_id: Identifier, actor: Reader, db: Db, after_id: AfterId = 0, limit: Limit = 50
) -> list[schemas.NoteOut]:
    return await service.list_notes(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, lead_id, after_id, limit
    )


@router.post("/leads/{lead_id}/notes", response_model=schemas.NoteOut, status_code=201)
async def add_lead_note(
    lead_id: Identifier, data: schemas.NoteIn, actor: Writer, db: Db
) -> schemas.NoteOut:
    return await service.add_note(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, lead_id, data
    )


@router.get(
    "/leads/{lead_id}/events",
    response_model=list[schemas.LeadEvent],
)
async def lead_events(
    lead_id: Identifier, actor: Reader, db: Db, limit: Limit = 50
) -> list[schemas.LeadEvent]:
    await _visible_lead(db, actor, lead_id)
    return await service.lead_events(db, actor.session.tenant_id, lead_id, limit)


@router.post("/leads/assign", response_model=schemas.AssignOut)
async def assign_leads(data: schemas.AssignIn, actor: Assigner, db: Db) -> schemas.AssignOut:
    return await service.assign_leads(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, data
    )


@router.delete("/leads/{lead_id}", status_code=204)
async def delete_lead(lead_id: Identifier, actor: Assigner, db: Db) -> None:
    """Deleting a lead removes its history for good: a manager's decision. A rep marks it lost."""
    await service.delete_lead(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, lead_id
    )


@router.get("/contacts/{contact_id}/account", response_model=schemas.CustomerAccountOut)
async def contact_account(
    contact_id: Identifier, actor: Reader, db: Db
) -> schemas.CustomerAccountOut:
    """What this customer was invoiced, paid and owes; amounts only for a role with money."""
    return await account.account(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )


@router.get("/contacts/{contact_id}", response_model=schemas.ContactOut)
async def contact(contact_id: Identifier, actor: Reader, db: Db) -> schemas.ContactOut:
    return await service.get_contact(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )


@router.patch("/contacts/{contact_id}", response_model=schemas.ContactOut)
async def update_contact(
    contact_id: Identifier, data: schemas.ContactUpdate, actor: Writer, db: Db
) -> schemas.ContactOut:
    return await service.update_contact(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        contact_id,
        data,
    )


@router.get("/contacts/{contact_id}/notes", response_model=list[schemas.CustomerNoteOut])
async def contact_notes(
    contact_id: Identifier, actor: Reader, db: Db, after_id: AfterId = 0, limit: Limit = 50
) -> list[schemas.CustomerNoteOut]:
    return await service.list_customer_notes(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id, after_id, limit
    )


@router.post(
    "/contacts/{contact_id}/notes", response_model=schemas.CustomerNoteOut, status_code=201
)
async def add_contact_note(
    contact_id: Identifier, data: schemas.CustomerNoteIn, actor: Writer, db: Db
) -> schemas.CustomerNoteOut:
    return await service.add_customer_note(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id, data
    )


@router.patch("/contacts/{contact_id}/consent", response_model=schemas.ContactOut)
async def update_contact_consent(
    contact_id: Identifier, data: schemas.ContactConsentUpdate, actor: Writer, db: Db
) -> schemas.ContactOut:
    return await service.update_contact_consent(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        contact_id,
        data,
    )


@router.get("/accounts", response_model=list[schemas.AccountRow])
async def list_accounts(
    actor: Reader,
    db: Db,
    q: str | None = None,
    after_id: AfterId = 0,
    limit: Limit = 50,
    crm_id: int | None = None,
) -> list[schemas.AccountRow]:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
    )
    return await accounts.list_accounts(db, scope, q, after_id, limit)


@router.get("/accounts/{account_id}", response_model=schemas.AccountOut)
async def get_account(account_id: Identifier, actor: Reader, db: Db) -> schemas.AccountOut:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    return await accounts.get_account(db, scope, account_id)


@router.patch("/accounts/{account_id}", response_model=schemas.AccountOut)
async def update_account(
    account_id: Identifier, data: schemas.AccountIn, actor: Writer, db: Db
) -> schemas.AccountOut:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    return await accounts.update_account(db, scope, actor.user.id, account_id, data)


@router.put("/contacts/{contact_id}/company", status_code=204)
async def set_contact_company(
    contact_id: Identifier, data: schemas.ContactAccountLink, actor: Writer, db: Db
) -> None:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    await accounts.set_contact_account(
        db, scope, actor.user.id, contact_id, int(data.accountId) if data.accountId else None
    )


@router.get("/customers/summary", response_model=schemas.CustomerSummaryOut)
async def customer_summary(
    actor: Reader, db: Db, crm_id: int | None = None
) -> schemas.CustomerSummaryOut:
    return await service.customer_summary(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
    )


@router.get("/customers", response_model=list[schemas.CustomerListRow])
async def customers(
    actor: Reader,
    db: Db,
    after_id: AfterId = 0,
    limit: Limit = 50,
    q: str | None = None,
    filter: str = "all",
    crm_id: int | None = None,
    owner_id: int | None = None,
    include_archived: bool = False,
) -> list[schemas.CustomerListRow]:
    return await service.list_customers(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        after_id,
        limit,
        q,
        filter,
        crm_id=crm_id,
        owner_id=owner_id,
        include_archived=include_archived,
    )


@router.get("/contacts/{contact_id}/impact")
async def contact_impact(contact_id: Identifier, actor: Reader, db: Db) -> dict:
    return await service.contact_impact(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )


@router.post("/contacts/{contact_id}/archive", status_code=204)
async def archive_contact(contact_id: Identifier, actor: Writer, db: Db) -> None:
    await service.archive_contact(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )


@router.post("/contacts/{contact_id}/restore", status_code=204)
async def restore_contact(contact_id: Identifier, actor: Writer, db: Db) -> None:
    await service.restore_contact(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )


@router.delete("/contacts/{contact_id}", status_code=204)
async def delete_contact(contact_id: Identifier, actor: Writer, db: Db) -> None:
    await service.delete_contact(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )


@router.get("/contacts/{contact_id}/journey", response_model=list[schemas.JourneyEvent])
async def contact_journey(
    contact_id: Identifier, actor: Reader, db: Db, limit: Limit = 50
) -> list[schemas.JourneyEvent]:
    return await service.contact_journey(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id, limit
    )


@router.post("/contacts/bulk-assign", response_model=schemas.BulkResult)
async def contacts_bulk_assign(
    data: schemas.ContactBulkAssignIn, actor: Assigner, db: Db
) -> schemas.BulkResult:
    return await service.contact_bulk_assign(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, data
    )


@router.post("/contacts/bulk-stage", response_model=schemas.BulkResult)
async def contacts_bulk_stage(
    data: schemas.ContactBulkStageIn, actor: Writer, db: Db
) -> schemas.BulkResult:
    return await service.contact_bulk_stage(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, data
    )


@router.get("/deals", response_model=list[schemas.DealOut])
async def deals_list(
    actor: Reader,
    db: Db,
    after_id: AfterId = 0,
    limit: Limit = 100,
    stage: str | None = None,
    owner_id: int | None = None,
    crm_id: int | None = None,
) -> list[schemas.DealOut]:
    return await deals.list_deals(
        db,
        actor,
        after_id,
        limit,
        stage=stage,
        owner_id=owner_id,
        crm_id=crm_id,
    )


@router.get("/deals/{deal_id}", response_model=schemas.DealOut)
async def deal_detail(deal_id: Identifier, actor: Reader, db: Db) -> schemas.DealOut:
    return deals.output(*await deals.get(db, actor, deal_id))


@router.post("/leads/{lead_id}/deal", response_model=schemas.DealOut)
async def create_deal(
    lead_id: Identifier, data: schemas.DealValues, actor: Writer, db: Db
) -> schemas.DealOut:
    return await deals.create(db, actor, lead_id, data)


@router.put("/deals/{deal_id}", response_model=schemas.DealOut)
async def update_deal(
    deal_id: Identifier, data: schemas.DealUpdate, actor: Writer, db: Db
) -> schemas.DealOut:
    return await deals.update(db, actor, deal_id, data)


@router.get("/deals/{deal_id}/events", response_model=list[schemas.DealEvent])
async def deal_events(
    deal_id: Identifier,
    actor: Reader,
    db: Db,
    before_id: Identifier | None = None,
    limit: Limit = 50,
) -> list[schemas.DealEvent]:
    return await deals.events(db, actor, deal_id, before_id, limit)


@router.get("/lost-reasons", response_model=list[schemas.LostReasonOut])
async def lost_reasons(
    actor: Assigner,
    db: Db,
    days: Annotated[int, Query(ge=1, le=366)] = 90,
    crm_id: int | None = None,
) -> list[schemas.LostReasonOut]:
    """Why the company's leads were lost in the last few days, for whoever runs the team."""
    today = datetime.now(IST).date()
    reasons = await overview.lost_reasons(
        db, actor.session.tenant_id, today - timedelta(days=days - 1), today, crm_id=crm_id
    )
    return [
        schemas.LostReasonOut(
            category=item.category, label=item.label, count=item.count, value=str(item.value)
        )
        for item in reasons
    ]


# ---------------------------------------------------------------------------
# Lead & Contact detail (360-degree views)
# ---------------------------------------------------------------------------


@router.get("/leads/{lead_id}/detail", response_model=schemas.LeadDetailOut)
async def lead_detail_view(lead_id: Identifier, actor: Reader, db: Db) -> schemas.LeadDetailOut:
    return await service.lead_detail(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, lead_id
    )


@router.get("/contacts/{contact_id}/detail", response_model=schemas.ContactDetailOut)
async def contact_detail_view(
    contact_id: Identifier,
    actor: Reader,
    db: Db,
) -> schemas.ContactDetailOut:
    return await service.contact_detail(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )


# ---------------------------------------------------------------------------
# Activities
# ---------------------------------------------------------------------------


@router.get("/activities", response_model=list[schemas.ActivityOut])
async def list_activities(
    actor: Reader,
    db: Db,
    scope: str = "mine",
    bucket: str | None = None,
    contact_id: Identifier | None = None,
    lead_id: Identifier | None = None,
    deal_id: Identifier | None = None,
    assignee_id: Identifier | None = None,
    limit: Limit = 50,
    cursor: str | None = None,
    crm_id: int | None = None,
    kind: str | None = None,
    q: str | None = None,
    due_from: date | None = None,
    due_to: date | None = None,
) -> list[schemas.ActivityOut]:
    return await activities.list_activities(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        scope=scope,
        bucket=bucket,
        from_date=activities.ist_day_start(due_from) if due_from else None,
        to_date=activities.ist_day_start(due_to + timedelta(days=1)) if due_to else None,
        contact_id=contact_id,
        lead_id=lead_id,
        deal_id=deal_id,
        assignee_id=assignee_id,
        kind=kind,
        crm_id=crm_id,
        q=q,
        limit=limit,
        cursor=cursor,
    )


@router.get("/activities/summary", response_model=schemas.ActivitySummaryOut)
async def activities_summary(
    actor: Reader,
    db: Db,
    scope: str = "mine",
    crm_id: int | None = None,
) -> schemas.ActivitySummaryOut:
    return await activities.activity_summary(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        scope=scope,
        crm_id=crm_id,
    )


@router.get("/activities/analysis", response_model=schemas.ActivityAnalysisOut)
async def activities_analysis(
    actor: Reader,
    db: Db,
    scope: schemas.ActivityScope = "mine",
    crm_id: int | None = None,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
) -> schemas.ActivityAnalysisOut:
    return await activities.analysis(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        scope=scope,
        crm_id=crm_id,
        days=days,
    )


@router.get("/activities/team", response_model=list[schemas.ActivityTeamMemberOut])
async def activities_team(
    actor: Reader,
    db: Db,
    crm_id: int | None = None,
) -> list[schemas.ActivityTeamMemberOut]:
    return await activities.team_stats(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        crm_id=crm_id,
    )


@router.post("/activities", response_model=schemas.ActivityOut, status_code=201)
async def create_activity(
    data: schemas.ActivityIn,
    actor: Writer,
    db: Db,
) -> schemas.ActivityOut:
    return await activities.create_activity(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        data,
    )


@router.get("/activities/morning-summary", response_model=schemas.MorningSummaryOut)
async def get_morning_summary(actor: Reader, db: Db) -> schemas.MorningSummaryOut:
    return await activities.morning_summary(db, actor.session.tenant_id, actor.user.id)


@router.put("/activities/morning-summary", response_model=schemas.MorningSummaryOut)
async def put_morning_summary(
    data: schemas.MorningSummaryIn, actor: Reader, db: Db
) -> schemas.MorningSummaryOut:
    """Each person's own choice, so reading CRM is enough to change it."""
    return await activities.set_morning_summary(db, actor.session.tenant_id, actor.user.id, data)


@router.get("/activities/{activity_id}/history", response_model=list[schemas.ActivityHistoryEntry])
async def activity_history(
    activity_id: Identifier, actor: Reader, db: Db
) -> list[schemas.ActivityHistoryEntry]:
    return await activities.history(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, activity_id
    )


@router.get("/activities/{activity_id}", response_model=schemas.ActivityOut)
async def get_activity(activity_id: Identifier, actor: Reader, db: Db) -> schemas.ActivityOut:
    return await activities.get_one(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, activity_id
    )


@router.patch("/activities/{activity_id}", response_model=schemas.ActivityOut)
async def update_activity(
    activity_id: Identifier,
    data: schemas.ActivityUpdate,
    actor: Writer,
    db: Db,
) -> schemas.ActivityOut:
    return await activities.update_activity(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        activity_id,
        data,
    )


@router.post("/activities/{activity_id}/complete", response_model=schemas.ActivityOut)
async def complete_activity(
    activity_id: Identifier,
    data: schemas.ActivityCompleteIn,
    actor: Writer,
    db: Db,
) -> schemas.ActivityOut:
    return await activities.complete_activity(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        activity_id,
        data,
    )


@router.post("/activities/{activity_id}/reschedule", response_model=schemas.ActivityOut)
async def reschedule_activity(
    activity_id: Identifier,
    data: schemas.ActivityRescheduleIn,
    actor: Writer,
    db: Db,
) -> schemas.ActivityOut:
    return await activities.reschedule_activity(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        activity_id,
        data,
    )


@router.post("/activities/{activity_id}/reopen", response_model=schemas.ActivityOut)
async def reopen_activity(
    activity_id: Identifier,
    actor: Writer,
    db: Db,
) -> schemas.ActivityOut:
    return await activities.reopen_activity(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        activity_id,
    )


@router.post("/activities/bulk")
async def activities_bulk(
    data: schemas.ActivityBulkIn,
    actor: Writer,
    db: Db,
) -> dict:
    return await activities.bulk_action(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        data,
    )


@router.delete("/activities/{activity_id}", status_code=204)
async def delete_activity(activity_id: Identifier, actor: Writer, db: Db) -> None:
    await activities.delete_activity(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        activity_id,
    )


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------


@router.get("/tags", response_model=list[schemas.TagOut])
async def list_tags(actor: Reader, db: Db) -> list[schemas.TagOut]:
    return await tags.list_tags(db, actor.session.tenant_id)


@router.post("/tags", response_model=schemas.TagOut, status_code=201)
async def create_tag(data: schemas.TagIn, actor: Writer, db: Db) -> schemas.TagOut:
    return await tags.create_tag(db, actor.session.tenant_id, actor.user.id, data)


@router.delete("/tags/{tag_id}", status_code=204)
async def delete_tag(tag_id: Identifier, actor: Assigner, db: Db) -> None:
    await tags.delete_tag(db, actor.session.tenant_id, actor.user.id, tag_id)


@router.get("/leads/{lead_id}/tags", response_model=list[schemas.TagOut])
async def lead_tags(lead_id: Identifier, actor: Reader, db: Db) -> list[schemas.TagOut]:
    """The lead's tags, for someone allowed to see the lead."""
    tenant_id = actor.session.tenant_id
    await service._visible_lead(db, tenant_id, actor.user.id, actor.permissions, lead_id)
    return await tags.tags_for_lead(db, tenant_id, lead_id)


@router.post("/leads/{lead_id}/tags", status_code=204)
async def tag_lead(
    lead_id: Identifier,
    data: schemas.TagAttach,
    actor: Writer,
    db: Db,
) -> None:
    await ensure_visible(db, actor, "lead", lead_id)
    await tags.tag_lead(
        db,
        actor.session.tenant_id,
        actor.user.id,
        lead_id,
        int(data.tagId),
    )


@router.delete("/leads/{lead_id}/tags/{tag_id}", status_code=204)
async def untag_lead(lead_id: Identifier, tag_id: Identifier, actor: Writer, db: Db) -> None:
    await ensure_visible(db, actor, "lead", lead_id)
    await tags.untag_lead(db, actor.session.tenant_id, actor.user.id, lead_id, tag_id)


@router.post("/contacts/{contact_id}/tags", status_code=204)
async def tag_contact(
    contact_id: Identifier,
    data: schemas.TagAttach,
    actor: Writer,
    db: Db,
) -> None:
    await ensure_visible(db, actor, "contact", contact_id)
    await tags.tag_contact(
        db,
        actor.session.tenant_id,
        actor.user.id,
        contact_id,
        int(data.tagId),
    )


@router.delete("/contacts/{contact_id}/tags/{tag_id}", status_code=204)
async def untag_contact(
    contact_id: Identifier,
    tag_id: Identifier,
    actor: Writer,
    db: Db,
) -> None:
    await ensure_visible(db, actor, "contact", contact_id)
    await tags.untag_contact(db, actor.session.tenant_id, actor.user.id, contact_id, tag_id)


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------


@router.get("/products", response_model=list[schemas.ProductOut])
async def list_products(
    actor: Reader,
    db: Db,
    all: bool = False,
) -> list[schemas.ProductOut]:
    return await products.list_products(db, actor.session.tenant_id, active_only=not all)


@router.post("/products", response_model=schemas.ProductOut, status_code=201)
async def create_product(
    data: schemas.ProductIn, actor: PricingManager, db: Db
) -> schemas.ProductOut:
    return await products.create_product(db, actor.session.tenant_id, actor.user.id, data)


@router.patch("/products/{product_id}", response_model=schemas.ProductOut)
async def update_product(
    product_id: Identifier,
    data: schemas.ProductUpdate,
    actor: PricingManager,
    db: Db,
) -> schemas.ProductOut:
    return await products.update_product(
        db,
        actor.session.tenant_id,
        actor.user.id,
        product_id,
        data,
    )


@router.delete("/products/{product_id}", status_code=204)
async def delete_product(product_id: Identifier, actor: PricingManager, db: Db) -> None:
    await products.delete_product(db, actor.session.tenant_id, actor.user.id, product_id)


# ---------------------------------------------------------------------------
# Deal items
# ---------------------------------------------------------------------------


@router.get("/deals/{deal_id}/items", response_model=list[schemas.DealItemOut])
async def list_deal_items(deal_id: Identifier, actor: Reader, db: Db) -> list[schemas.DealItemOut]:
    return await deal_items.list_items(db, actor, deal_id)


@router.post("/deals/{deal_id}/items", response_model=schemas.DealItemOut, status_code=201)
async def add_deal_item(
    deal_id: Identifier, data: schemas.DealItemIn, actor: Writer, db: Db
) -> schemas.DealItemOut:
    return await deal_items.add_item(db, actor, deal_id, data)


@router.put("/deals/{deal_id}/items/{item_id}", response_model=schemas.DealItemOut)
async def update_deal_item(
    deal_id: Identifier,
    item_id: Identifier,
    data: schemas.DealItemUpdate,
    actor: Writer,
    db: Db,
) -> schemas.DealItemOut:
    return await deal_items.update_item(db, actor, deal_id, item_id, data)


@router.delete("/deals/{deal_id}/items/{item_id}", status_code=204)
async def remove_deal_item(deal_id: Identifier, item_id: Identifier, actor: Writer, db: Db) -> None:
    await deal_items.remove_item(db, actor, deal_id, item_id)


@router.put("/deals/{deal_id}/owner", response_model=schemas.DealOut)
async def change_deal_owner(
    deal_id: Identifier, data: schemas.DealOwnerIn, actor: Assigner, db: Db
) -> schemas.DealOut:
    return await deals.change_owner(db, actor, deal_id, data)


@router.get("/deals/{deal_id}/splits", response_model=list[schemas.SplitOut])
async def deal_splits(deal_id: Identifier, actor: Reader, db: Db) -> list[schemas.SplitOut]:
    return await deals.splits(db, actor, deal_id)


@router.put("/deals/{deal_id}/splits", response_model=list[schemas.SplitOut])
async def set_deal_splits(
    deal_id: Identifier, data: schemas.SplitsIn, actor: Assigner, db: Db
) -> list[schemas.SplitOut]:
    return await deals.set_splits(db, actor, deal_id, data)


# ---------------------------------------------------------------------------
# Dashboard & Reports
# ---------------------------------------------------------------------------


async def _report_scope(
    db: Db, actor: Actor, crm_id: int | None
) -> tuple[crm_access.CrmScope, CompanyCalendar]:
    """What this person may see, and the company's clock: the same for every dashboard figure."""
    tenant_id = actor.session.tenant_id
    scope = await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions, crm_id)
    return scope, await company_calendar(db, tenant_id)


@router.get("/dashboard/stats", response_model=schemas.DashboardStats)
async def dashboard_stats(
    actor: Reader,
    db: Db,
    crm_id: int | None = None,
) -> schemas.DashboardStats:
    return await reports.dashboard_stats(
        db, *await _report_scope(db, actor, crm_id), pool="leads:assign" in actor.permissions
    )


@router.get("/dashboard/funnel", response_model=list[schemas.FunnelData])
async def dashboard_funnel(
    actor: Reader,
    db: Db,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
    crm_id: int | None = None,
) -> list[schemas.FunnelData]:
    return await reports.funnel_data(db, *await _report_scope(db, actor, crm_id), days)


@router.get("/dashboard/reps", response_model=list[schemas.RepPerformance])
async def dashboard_reps(
    actor: Reader,
    db: Db,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
    crm_id: int | None = None,
) -> list[schemas.RepPerformance]:
    return await reports.rep_performance(db, *await _report_scope(db, actor, crm_id), days)


@router.get("/dashboard/sources", response_model=list[schemas.SourceBreakdown])
async def dashboard_sources(
    actor: Reader,
    db: Db,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
    crm_id: int | None = None,
) -> list[schemas.SourceBreakdown]:
    return await reports.source_breakdown(db, *await _report_scope(db, actor, crm_id), days)


@router.get("/dashboard/daily", response_model=list[schemas.DailyPoint])
async def dashboard_daily(
    actor: Reader,
    db: Db,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
    crm_id: int | None = None,
) -> list[schemas.DailyPoint]:
    return await reports.daily_trend(db, *await _report_scope(db, actor, crm_id), days)


@router.get("/dashboard/revenue-trend", response_model=list[schemas.RevenueTrendPoint])
async def dashboard_revenue_trend(
    actor: Reader,
    db: Db,
    months: Annotated[int, Query(ge=1, le=24)] = 12,
    crm_id: int | None = None,
) -> list[schemas.RevenueTrendPoint]:
    return await reports.revenue_trend(db, *await _report_scope(db, actor, crm_id), months)


@router.get("/dashboard/cycle-trend", response_model=list[schemas.CycleTrendPoint])
async def dashboard_cycle_trend(
    actor: Reader,
    db: Db,
    months: Annotated[int, Query(ge=1, le=24)] = 12,
    crm_id: int | None = None,
) -> list[schemas.CycleTrendPoint]:
    return await reports.cycle_trend(db, *await _report_scope(db, actor, crm_id), months)


@router.get("/dashboard/activity-stats", response_model=list[schemas.ActivityStatsOut])
async def dashboard_activity_stats(
    actor: Reader,
    db: Db,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
    crm_id: int | None = None,
) -> list[schemas.ActivityStatsOut]:
    return await reports.activity_stats(db, *await _report_scope(db, actor, crm_id), days)


# ---------------------------------------------------------------------------
# Bulk operations
# ---------------------------------------------------------------------------


@router.post("/leads/bulk-stage", response_model=schemas.BulkResult)
async def bulk_stage(data: schemas.BulkStageIn, actor: Writer, db: Db) -> schemas.BulkResult:
    return await service.bulk_stage(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        data,
    )


@router.post("/leads/bulk-delete", response_model=schemas.BulkResult)
async def bulk_delete(data: schemas.BulkDeleteIn, actor: Assigner, db: Db) -> schemas.BulkResult:
    return await service.bulk_delete(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        data,
    )


# ---------------------------------------------------------------------------
# Contacts directory
# ---------------------------------------------------------------------------


@router.get("/contacts", response_model=list[schemas.ContactListRow])
async def list_contacts(
    actor: Reader,
    db: Db,
    q: str | None = None,
    tag_id: Identifier | None = None,
    after_id: AfterId = 0,
    limit: Limit = 50,
) -> list[schemas.ContactListRow]:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    return await contacts_list.list_contacts(
        db,
        actor.session.tenant_id,
        # Only people with a lead this person may see; everyone for company-wide readers.
        visible_leads=None if scope.owners is None and scope.crm_ids is None else scope.leads(),
        search=q,
        tag_id=tag_id,
        after_id=after_id,
        limit=limit,
    )


# ---------------------------------------------------------------------------
# Lead scoring
# ---------------------------------------------------------------------------


@router.get("/leads/{lead_id}/score", response_model=schemas.LeadScoreOut)
async def lead_score(lead_id: Identifier, actor: Reader, db: Db) -> schemas.LeadScoreOut:
    await _visible_lead(db, actor, lead_id)
    return await scoring.get_lead_score(db, actor.session.tenant_id, lead_id)


@router.post("/leads/score-all", response_model=schemas.BulkScoreResult)
async def score_all_leads(actor: Writer, db: Db) -> schemas.BulkScoreResult:
    return await scoring.bulk_score_leads(db, actor.session.tenant_id)


# ---------------------------------------------------------------------------
# Sales forecasting & targets
# ---------------------------------------------------------------------------


@router.get("/forecast", response_model=schemas.ForecastOut)
async def get_forecast(
    actor: Reader,
    db: Db,
    period: str = Query(pattern=r"^\d{4}-\d{2}$"),
    crm_id: int | None = None,
) -> schemas.ForecastOut:
    return await forecasting.get_forecast(
        db,
        *await _report_scope(db, actor, crm_id),
        period,
        pool="leads:assign" in actor.permissions,
    )


@router.get("/forecast/reps", response_model=list[schemas.RepAttainmentOut])
async def forecast_reps(
    actor: Reader,
    db: Db,
    period: str = Query(pattern=r"^\d{4}-\d{2}$"),
    crm_id: int | None = None,
) -> list[schemas.RepAttainmentOut]:
    return await forecasting.rep_attainment(db, *await _report_scope(db, actor, crm_id), period)


@router.post("/targets", response_model=schemas.TargetOut, status_code=201)
async def set_target(
    data: schemas.TargetIn, actor: GoalsManager, db: Db, crm_id: int | None = None
) -> schemas.TargetOut:
    """Setting a target is a manager's decision, not every rep's (goals:manage): for people in
    his team; the company's or a workspace's target is the owner's and admins'."""
    from janus_api.goals import access as goal_access

    kind = "person" if data.ownerId else "workspace" if crm_id is not None else "company"
    await goal_access.ensure_may_set(db, actor, kind, data.ownerId)
    return await forecasting.set_target(
        db,
        actor.session.tenant_id,
        actor.user.id,
        data,
        crm_id=crm_id,
    )


@router.get("/targets", response_model=list[schemas.TargetOut])
async def list_targets(
    actor: Reader,
    db: Db,
    period: str | None = None,
    crm_id: int | None = None,
) -> list[schemas.TargetOut]:
    from janus_api.goals import access as goal_access

    found = await forecasting.list_targets(db, actor.session.tenant_id, period, crm_id=crm_id)
    people = await goal_access.reach(db, actor)
    return [
        t
        for t in found
        if goal_access.may_see(people, "person" if t.ownerId else "company", t.ownerId)
    ]


# ---------------------------------------------------------------------------
# Custom fields
# ---------------------------------------------------------------------------


@router.get(
    "/custom-fields/{entity_type}",
    response_model=list[schemas.CustomFieldDefOut],
)
async def list_custom_field_defs(
    entity_type: str,
    actor: Reader,
    db: Db,
) -> list[schemas.CustomFieldDefOut]:
    return await custom_fields.list_field_defs(db, actor.session.tenant_id, entity_type)


@router.post("/custom-fields", response_model=schemas.CustomFieldDefOut, status_code=201)
async def create_custom_field_def(
    data: schemas.CustomFieldDefIn,
    actor: Admin,
    db: Db,
) -> schemas.CustomFieldDefOut:
    return await custom_fields.create_field_def(db, actor.session.tenant_id, actor.user.id, data)


@router.patch("/custom-fields/{field_id}", response_model=schemas.CustomFieldDefOut)
async def update_custom_field_def(
    field_id: Identifier,
    data: schemas.CustomFieldDefUpdate,
    actor: Admin,
    db: Db,
) -> schemas.CustomFieldDefOut:
    return await custom_fields.update_field_def(
        db, actor.session.tenant_id, actor.user.id, field_id, data
    )


@router.delete("/custom-fields/{field_id}", status_code=204)
async def delete_custom_field_def(field_id: Identifier, actor: Admin, db: Db) -> None:
    await custom_fields.delete_field_def(db, actor.session.tenant_id, actor.user.id, field_id)


@router.get(
    "/custom-field-values/{entity_type}/{entity_id}",
    response_model=list[schemas.CustomFieldValueOut],
)
async def get_custom_field_values(
    entity_type: str,
    entity_id: Identifier,
    actor: Reader,
    db: Db,
) -> list[schemas.CustomFieldValueOut]:
    await ensure_visible(db, actor, entity_type, entity_id)
    return await custom_fields.get_field_values(db, actor.session.tenant_id, entity_type, entity_id)


@router.put(
    "/custom-field-values/{entity_type}/{entity_id}/{field_id}",
    response_model=schemas.CustomFieldValueOut,
)
async def set_custom_field_value(
    entity_type: str,
    entity_id: Identifier,
    field_id: Identifier,
    data: schemas.CustomFieldValueIn,
    actor: Writer,
    db: Db,
) -> schemas.CustomFieldValueOut:
    await ensure_visible(db, actor, entity_type, entity_id)
    return await custom_fields.set_field_value(
        db, actor.session.tenant_id, field_id, entity_type, entity_id, data
    )


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------

IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/svg+xml"}


@router.get("/attachments/{attachment_id}/file")
async def download_attachment(
    attachment_id: Identifier,
    actor: Reader,
    db: Db,
) -> Response:
    a = await attachments.get_attachment(db, actor.session.tenant_id, attachment_id)
    await ensure_visible(db, actor, a.entity_type, a.entity_id)
    full_path = os.path.join(attachments.UPLOAD_DIR, a.storage_key)
    if not os.path.exists(full_path):
        return Response(status_code=404)
    with open(full_path, "rb") as f:
        data = f.read()
    disposition = (
        "inline"
        if a.content_type in IMAGE_TYPES or a.content_type == "application/pdf"
        else "inline"
    )
    name = quote(a.filename)
    return Response(
        content=data,
        media_type=a.content_type,
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{name}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-cache",
        },
    )


@router.delete("/attachments/{attachment_id}", status_code=204)
async def delete_attachment(
    attachment_id: Identifier,
    actor: Writer,
    db: Db,
) -> None:
    a = await attachments.get_attachment(db, actor.session.tenant_id, attachment_id)
    await ensure_visible(db, actor, a.entity_type, a.entity_id)
    await attachments.delete_attachment(db, actor.session.tenant_id, actor.user.id, attachment_id)


@router.get(
    "/attachments/{entity_type}/{entity_id}",
    response_model=list[schemas.AttachmentOut],
)
async def list_entity_attachments(
    entity_type: str,
    entity_id: Identifier,
    actor: Reader,
    db: Db,
) -> list[schemas.AttachmentOut]:
    await ensure_visible(db, actor, entity_type, entity_id)
    return await attachments.list_attachments(db, actor.session.tenant_id, entity_type, entity_id)


@router.post(
    "/attachments/{entity_type}/{entity_id}",
    response_model=schemas.AttachmentOut,
    status_code=201,
)
async def upload_attachment(
    entity_type: str,
    entity_id: Identifier,
    actor: Writer,
    db: Db,
    file: UploadFile,
) -> schemas.AttachmentOut:
    _ALLOWED_ENTITY_TYPES = {"customer", "lead", "deal", "contact"}
    if entity_type not in _ALLOWED_ENTITY_TYPES:
        raise HTTPException(422, f"entity_type must be one of {sorted(_ALLOWED_ENTITY_TYPES)}")
    await ensure_visible(db, actor, entity_type, entity_id)
    _MAX_UPLOAD = 5 * 1024 * 1024
    content = await file.read(_MAX_UPLOAD + 1)
    if len(content) > _MAX_UPLOAD:
        raise HTTPException(413, "File must be 5 MB or smaller")
    filename = os.path.basename(file.filename or "unnamed")
    return await attachments.create_attachment(
        db,
        actor.session.tenant_id,
        actor.user.id,
        entity_type,
        entity_id,
        filename,
        file.content_type or "application/octet-stream",
        content,
    )


# ---------------------------------------------------------------------------
# Omnichannel templates
# ---------------------------------------------------------------------------


@router.get("/templates", response_model=list[tpl_schemas.TemplateOut])
async def list_templates(
    actor: Reader,
    db: Db,
    channel: str | None = None,
    status: str | None = None,
    category: str | None = None,
    folder: str | None = None,
    search: str | None = None,
    include_archived: bool = False,
) -> list[tpl_schemas.TemplateOut]:
    return await template_service.list_templates(
        db,
        actor.session.tenant_id,
        channel=channel,
        status=status,
        category=category,
        folder=folder,
        search=search,
        include_archived=include_archived,
    )


@router.get("/templates/summary", response_model=tpl_schemas.TemplateSummary)
async def get_template_summary(actor: Reader, db: Db) -> tpl_schemas.TemplateSummary:
    return await template_service.get_summary(db, actor.session.tenant_id)


@router.get("/templates/variables")
async def get_template_variables() -> list[dict]:
    return tpl_schemas.CRM_VARIABLES


@router.get("/templates/languages")
async def get_template_languages() -> dict[str, str]:
    return tpl_schemas.SUPPORTED_LANGUAGES


@router.post("/templates", response_model=tpl_schemas.TemplateOut, status_code=201)
async def create_template(
    actor: TemplatesManager,
    db: Db,
    data: tpl_schemas.TemplateCreateIn,
) -> tpl_schemas.TemplateOut:
    return await template_service.create_template(db, actor.session.tenant_id, actor.user.id, data)


@router.patch("/templates/{template_id}", response_model=tpl_schemas.TemplateOut)
async def update_template(
    template_id: Identifier,
    actor: TemplatesManager,
    db: Db,
    data: tpl_schemas.TemplateUpdateIn,
) -> tpl_schemas.TemplateOut:
    return await template_service.update_template(
        db, actor.session.tenant_id, actor.user.id, template_id, data
    )


@router.post("/templates/{template_id}/duplicate", response_model=tpl_schemas.TemplateOut)
async def duplicate_template(
    template_id: Identifier, actor: TemplatesManager, db: Db
) -> tpl_schemas.TemplateOut:
    return await template_service.duplicate_template(
        db, actor.session.tenant_id, actor.user.id, template_id
    )


@router.post("/templates/{template_id}/archive", response_model=tpl_schemas.TemplateOut)
async def archive_template(
    template_id: Identifier, actor: TemplatesManager, db: Db
) -> tpl_schemas.TemplateOut:
    return await template_service.archive_template(
        db, actor.session.tenant_id, actor.user.id, template_id
    )


@router.post("/templates/{template_id}/restore", response_model=tpl_schemas.TemplateOut)
async def restore_template(
    template_id: Identifier, actor: TemplatesManager, db: Db
) -> tpl_schemas.TemplateOut:
    return await template_service.restore_template(
        db, actor.session.tenant_id, actor.user.id, template_id
    )


@router.delete("/templates/{template_id}", status_code=204)
async def delete_template(template_id: Identifier, actor: TemplatesManager, db: Db) -> None:
    await template_service.delete_template(db, actor.session.tenant_id, actor.user.id, template_id)


@router.get(
    "/templates/{template_id}/versions", response_model=list[tpl_schemas.TemplateVersionOut]
)
async def get_template_versions(
    template_id: Identifier, actor: Reader, db: Db
) -> list[tpl_schemas.TemplateVersionOut]:
    return await template_service.get_versions(db, actor.session.tenant_id, template_id)


@router.post("/templates/validate", response_model=tpl_schemas.TemplateValidationResult)
async def validate_template(
    data: tpl_schemas.TemplateCreateIn,
    actor: Reader,
    db: Db,
) -> tpl_schemas.TemplateValidationResult:
    return template_service.validate_template(
        data.channel,
        {
            "name": data.name,
            "category": data.category,
            "language": data.language,
            "subject": data.subject,
            "bodyHtml": data.bodyHtml,
            "components": data.components.model_dump() if data.components else None,
        },
    )


# ---------------------------------------------------------------------------
# Email templates
# ---------------------------------------------------------------------------


@router.get("/email-templates", response_model=list[schemas.EmailTemplateOut])
async def list_email_templates(
    actor: Reader,
    db: Db,
    category: str | None = None,
) -> list[schemas.EmailTemplateOut]:
    return await email_templates.list_templates(db, actor.session.tenant_id, category)


@router.post("/email-templates", response_model=schemas.EmailTemplateOut, status_code=201)
async def create_email_template(
    data: schemas.EmailTemplateIn,
    actor: TemplatesManager,
    db: Db,
) -> schemas.EmailTemplateOut:
    return await email_templates.create_template(db, actor.session.tenant_id, actor.user.id, data)


@router.patch("/email-templates/{template_id}", response_model=schemas.EmailTemplateOut)
async def update_email_template(
    template_id: Identifier,
    data: schemas.EmailTemplateUpdate,
    actor: TemplatesManager,
    db: Db,
) -> schemas.EmailTemplateOut:
    return await email_templates.update_template(
        db, actor.session.tenant_id, actor.user.id, template_id, data
    )


@router.delete("/email-templates/{template_id}", status_code=204)
async def delete_email_template(
    template_id: Identifier,
    actor: TemplatesManager,
    db: Db,
) -> None:
    await email_templates.delete_template(db, actor.session.tenant_id, actor.user.id, template_id)


@router.post(
    "/email-templates/{template_id}/render",
    response_model=schemas.TemplateRenderOut,
)
async def render_email_template(
    template_id: Identifier,
    data: schemas.TemplateRenderIn,
    actor: Reader,
    db: Db,
) -> schemas.TemplateRenderOut:
    return await email_templates.render_template(
        db, actor.session.tenant_id, template_id, data.context
    )


# ---------------------------------------------------------------------------
# Web forms
# ---------------------------------------------------------------------------


@router.get("/web-forms", response_model=list[schemas.WebFormOut])
async def list_web_forms(
    actor: Reader,
    db: Db,
    crm_id: int | None = None,
) -> list[schemas.WebFormOut]:
    return await web_forms.list_forms(
        db,
        actor.session.tenant_id,
        crm_id=crm_id,
    )


@router.post("/web-forms", response_model=schemas.WebFormOut, status_code=201)
async def create_web_form(
    data: schemas.WebFormIn,
    actor: SourcesManager,
    db: Db,
    crm_id: int | None = None,
) -> schemas.WebFormOut:
    return await web_forms.create_form(
        db,
        actor.session.tenant_id,
        actor.user.id,
        data,
        crm_id=crm_id,
    )


@router.patch("/web-forms/{form_id}", response_model=schemas.WebFormOut)
async def update_web_form(
    form_id: Identifier,
    data: schemas.WebFormUpdate,
    actor: SourcesManager,
    db: Db,
) -> schemas.WebFormOut:
    return await web_forms.update_form(db, actor.session.tenant_id, actor.user.id, form_id, data)


@router.delete("/web-forms/{form_id}", status_code=204)
async def delete_web_form(form_id: Identifier, actor: SourcesManager, db: Db) -> None:
    f = await web_forms.list_forms(db, actor.session.tenant_id)
    target = next((form for form in f if str(form.id) == str(form_id)), None)
    if not target:
        from janus_api.core.errors import ApiError

        raise ApiError("form_not_found", "Web form not found", 404)
    await web_forms.update_form(
        db,
        actor.session.tenant_id,
        actor.user.id,
        form_id,
        schemas.WebFormUpdate(active=False),
    )


@router.get("/web-forms/{form_id}/embed")
async def web_form_embed(form_id: Identifier, actor: SourcesManager, db: Db) -> dict[str, str]:
    return await web_forms.embed(db, actor.session.tenant_id, form_id)


@router.post(
    "/web-forms/{slug}/submit",
    response_model=schemas.WebFormSubmitOut,
    status_code=201,
    openapi_extra={
        "requestBody": {
            "content": {
                "application/json": {"schema": schemas.WebFormSubmitIn.model_json_schema()},
                "application/x-www-form-urlencoded": {"schema": {"type": "object"}},
            }
        }
    },
)
async def submit_web_form(slug: str, db: Db, request: Request) -> Response:
    """A public submission. JSON ({"data": {...}}) from apps and scripts, or a plain HTML form
    post from the embed snippet (works without JavaScript): the browser is then sent to the
    form's thank-you page, or shown a short thank-you note. Same quota, size limit and bot trap
    either way."""
    from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

    from janus_api.crm.web_form_posts import read_submission, thank_you_html
    from janus_api.sources.schemas import ReceiptOut

    if not re.fullmatch(r"[a-z0-9][a-z0-9\-]{0,99}", slug):
        raise ApiError("form_not_found", "Form not found or inactive", 404)
    answers, browser, key = await read_submission(request)
    # Script calls from another site read the answer; nothing private is in it.
    cors = {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"}
    try:
        if answers.pop("_janus_hp", ""):
            # A bot filled the hidden field: thank it and keep nothing.
            receipt = ReceiptOut(id="0", duplicate=True)
        else:
            _tenant_id, receipt = await web_forms.submit_form(
                db, slug, answers, ip=request_ip(request), idempotency_key=key
            )
    except ApiError as error:
        if browser == "page":
            return HTMLResponse(thank_you_html(error.message, ok=False), error.status, cors)
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}}, error.status, cors
        )
    page = await web_forms.thank_you_page(db, slug)
    if browser == "page":
        if page:
            return RedirectResponse(page, 303, cors)
        return HTMLResponse(thank_you_html("Thank you. We will be in touch soon."), 200, cors)
    # The lead is made by the worker a moment later; the receipt is the visitor's proof.
    out = schemas.WebFormSubmitOut(
        receiptId=receipt.id, duplicate=receipt.duplicate, redirectUrl=page
    )
    return JSONResponse(out.model_dump(), 201, cors)


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------


@router.get(
    "/duplicates/{entity_type}",
    response_model=list[schemas.DuplicateGroupOut],
)
async def find_entity_duplicates(
    entity_type: str,
    actor: CompanyWide,
    db: Db,
) -> list[schemas.DuplicateGroupOut]:
    return await duplicates.find_duplicates(db, actor.session.tenant_id, entity_type)


@router.post(
    "/duplicates/{group_id}/merge",
    response_model=schemas.MergeResult,
)
async def merge_duplicates(
    group_id: Identifier,
    data: schemas.MergeIn,
    actor: CompanyWideWriter,
    db: Db,
) -> schemas.MergeResult:
    return await duplicates.merge_contacts(
        db,
        actor.session.tenant_id,
        actor.user.id,
        group_id,
        int(data.winnerId),
    )


@router.post("/duplicates/{group_id}/dismiss", status_code=204)
async def dismiss_duplicate(
    group_id: Identifier,
    actor: CompanyWideWriter,
    db: Db,
) -> None:
    await duplicates.dismiss_duplicate(db, actor.session.tenant_id, actor.user.id, group_id)


# ---------------------------------------------------------------------------
# CRM Workspaces
# ---------------------------------------------------------------------------


@router.get("/crm-workspaces", response_model=list[schemas.CrmWorkspaceOut])
async def list_crm_workspaces(actor: Reader, db: Db) -> list[schemas.CrmWorkspaceOut]:
    """The workspaces this person may open, counted as they see them."""
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    return await crm_workspace.list_crms(
        db,
        actor.session.tenant_id,
        owners=scope.owners,
        pool="leads:assign" in actor.permissions,
        crm_ids=scope.crm_ids,
    )


@router.post(
    "/crm-workspaces",
    response_model=schemas.CrmWorkspaceOut,
    status_code=201,
)
async def create_crm_workspace(
    data: schemas.CrmWorkspaceIn,
    actor: Admin,
    db: Db,
) -> schemas.CrmWorkspaceOut:
    return await crm_workspace.create_crm(
        db,
        actor.session.tenant_id,
        actor.user.id,
        data,
    )


@router.get("/crm-workspaces/{crm_id}", response_model=schemas.CrmWorkspaceOut)
async def get_crm_workspace(
    crm_id: Identifier,
    actor: Reader,
    db: Db,
) -> schemas.CrmWorkspaceOut:
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
    )
    return await crm_workspace.get_crm(
        db,
        actor.session.tenant_id,
        crm_id,
        owners=scope.owners,
        pool="leads:assign" in actor.permissions,
    )


@router.patch("/crm-workspaces/{crm_id}", response_model=schemas.CrmWorkspaceOut)
async def update_crm_workspace(
    crm_id: Identifier,
    data: schemas.CrmWorkspaceUpdate,
    actor: Admin,
    db: Db,
) -> schemas.CrmWorkspaceOut:
    return await crm_workspace.update_crm(
        db,
        actor.session.tenant_id,
        actor.user.id,
        crm_id,
        data,
    )


@router.post(
    "/crm-workspaces/{crm_id}/archive",
    response_model=schemas.CrmWorkspaceOut,
)
async def archive_crm_workspace(
    crm_id: Identifier,
    actor: Admin,
    db: Db,
) -> schemas.CrmWorkspaceOut:
    return await crm_workspace.archive_crm(
        db,
        actor.session.tenant_id,
        actor.user.id,
        crm_id,
    )


@router.get(
    "/crm-workspaces/{crm_id}/members",
    response_model=list[schemas.CrmMemberOut],
)
async def list_crm_members(
    crm_id: Identifier,
    actor: Reader,
    db: Db,
) -> list[schemas.CrmMemberOut]:
    return await crm_workspace.list_members(
        db,
        actor.session.tenant_id,
        crm_id,
    )


@router.post(
    "/crm-workspaces/{crm_id}/members",
    response_model=schemas.CrmMemberOut,
    status_code=201,
)
async def add_crm_member(
    crm_id: Identifier,
    data: schemas.CrmMemberIn,
    actor: Admin,
    db: Db,
) -> schemas.CrmMemberOut:
    return await crm_workspace.add_member(
        db,
        actor.session.tenant_id,
        actor.user.id,
        crm_id,
        data,
    )


@router.patch(
    "/crm-workspaces/{crm_id}/members/{member_id}",
    response_model=schemas.CrmMemberOut,
)
async def update_crm_member(
    crm_id: Identifier,
    member_id: Identifier,
    data: schemas.CrmMemberUpdate,
    actor: Admin,
    db: Db,
) -> schemas.CrmMemberOut:
    return await crm_workspace.update_member_role(
        db,
        actor.session.tenant_id,
        actor.user.id,
        crm_id,
        member_id,
        data.role,
    )


@router.delete(
    "/crm-workspaces/{crm_id}/members/{member_id}",
    status_code=204,
)
async def remove_crm_member(
    crm_id: Identifier,
    member_id: Identifier,
    actor: Admin,
    db: Db,
) -> None:
    await crm_workspace.remove_member(
        db,
        actor.session.tenant_id,
        actor.user.id,
        crm_id,
        member_id,
    )


# ── Contact entries (feedback / issues) ──────────────────────────────────

FEEDBACK_STATUSES = {"received", "reviewing", "responded", "closed"}
ISSUE_STATUSES = {"reported", "assigned", "working", "fixed", "closed"}


def _entry_out(e: ContactEntry) -> schemas.ContactEntryOut:
    return schemas.ContactEntryOut(
        id=str(e.id),
        contactId=str(e.contact_id),
        entryType=e.entry_type,
        subject=e.subject,
        body=e.body,
        status=e.status,
        priority=e.priority,
        assignedTo=e.assigned_to,
        createdBy=e.created_by,
        resolvedAt=e.resolved_at,
        createdAt=e.created_at,
    )


@router.get(
    "/contacts/{contact_id}/entries",
    response_model=list[schemas.ContactEntryOut],
)
async def list_contact_entries(
    contact_id: Identifier,
    actor: Reader,
    db: Db,
    entry_type: str | None = Query(default=None),
) -> list[schemas.ContactEntryOut]:
    await ensure_visible(db, actor, "contact", contact_id)
    tid = actor.session.tenant_id
    q = (
        select(ContactEntry)
        .where(ContactEntry.tenant_id == tid, ContactEntry.contact_id == int(contact_id))
        .order_by(ContactEntry.created_at.desc())
        .limit(100)
    )
    if entry_type:
        q = q.where(ContactEntry.entry_type == entry_type)
    rows = await db.scalars(q)
    return [_entry_out(r) for r in rows.all()]


@router.post(
    "/contacts/{contact_id}/entries",
    response_model=schemas.ContactEntryOut,
    status_code=201,
)
async def create_contact_entry(
    contact_id: Identifier,
    data: schemas.ContactEntryIn,
    actor: Writer,
    db: Db,
) -> schemas.ContactEntryOut:
    await ensure_visible(db, actor, "contact", contact_id)
    default_status = "received" if data.entryType == "feedback" else "reported"
    e = ContactEntry(
        tenant_id=actor.session.tenant_id,
        contact_id=int(contact_id),
        entry_type=data.entryType,
        subject=data.subject.strip(),
        body=data.body.strip(),
        status=default_status,
        priority=data.priority,
        assigned_to=data.assignedTo,
        created_by=actor.user.name,
    )
    db.add(e)
    await db.flush()
    return _entry_out(e)


@router.patch(
    "/contacts/{contact_id}/entries/{entry_id}",
    response_model=schemas.ContactEntryOut,
)
async def update_contact_entry(
    contact_id: Identifier,
    entry_id: Identifier,
    data: schemas.ContactEntryUpdate,
    actor: Writer,
    db: Db,
) -> schemas.ContactEntryOut:
    from janus_api.core.errors import ApiError
    from janus_api.core.security import now

    await ensure_visible(db, actor, "contact", contact_id)
    tid = actor.session.tenant_id
    e = await db.scalar(
        select(ContactEntry).where(
            ContactEntry.tenant_id == tid,
            ContactEntry.contact_id == int(contact_id),
            ContactEntry.id == int(entry_id),
        )
    )
    if e is None:
        raise ApiError("not_found", "Entry not found.", 404)
    if data.subject is not None:
        e.subject = data.subject.strip()
    if data.body is not None:
        e.body = data.body.strip()
    if data.status is not None:
        allowed = FEEDBACK_STATUSES if e.entry_type == "feedback" else ISSUE_STATUSES
        if data.status not in allowed:
            raise ApiError(
                "invalid_status", f"Status must be one of: {', '.join(sorted(allowed))}", 422
            )
        e.status = data.status
        if data.status in ("closed", "fixed", "responded"):
            e.resolved_at = now()
    if data.priority is not None:
        e.priority = data.priority
    if data.assignedTo is not None:
        e.assigned_to = data.assignedTo
    await db.flush()
    return _entry_out(e)


# ---------------------------------------------------------------------------
# Visibility guards shared by the routes above
# ---------------------------------------------------------------------------


async def _visible_lead(db: Db, actor: Actor, lead_id: int) -> Lead:
    """The lead if this person may see it, else 404 (the same rule as the lead list)."""
    return await service._visible_lead(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, lead_id
    )
