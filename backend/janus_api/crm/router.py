import os
import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import select

from janus_api.auth.models import User
from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require, require_any
from janus_api.core.errors import ApiError
from janus_api.crm import (
    account,
    accounts,
    activities,
    attachments,
    background,
    crm_access,
    crm_workspace,
    custom_fields,
    deal_items,
    deals,
    duplicates,
    exports,
    forecasting,
    products,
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
from janus_api.crm.field_security import FieldSecureRoute, current, refuse_claim
from janus_api.crm.models import ContactEntry, Lead, WebForm
from janus_api.crm.record_access import ensure_visible
from janus_api.org import service as org_service
from janus_api.org.overview import CompanyCalendar, company_calendar

router = APIRouter(prefix="/v1", tags=["CRM"], route_class=FieldSecureRoute)
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Writer = Annotated[Actor, Depends(require("leads:write"))]
# Finding and merging duplicates looks across every rep's customers, so it needs company-wide reach.
CompanyWide = Annotated[Actor, Depends(require("leads:read_all"))]
GoalsManager = Annotated[Actor, Depends(require("goals:manage"))]
# Any of the forecast permissions opens the forecast; "See every forecast" shows others' figures.
ForecastReader = Annotated[
    Actor, Depends(require_any("forecast:submit", "forecast:adjust", "forecast:read_all"))
]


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
    # Taking a lead sets its owner: not for a role that may not change who owns a lead.
    if "owner" in current().locked:
        raise refuse_claim()
    return await service.claim_lead(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, lead_id
    )


FollowUpQ = Annotated[str | None, Query(pattern="^(has|none|overdue|due)$")]
LeadSortQ = Annotated[
    str | None, Query(pattern="^(newest|oldest|follow_up|last_activity|name|score)$")
]
GradeQ = Annotated[str | None, Query(pattern="^(hot|warm|cold)$")]
OwnerQ = Annotated[str | None, Query(pattern="^(me|none|[0-9]{1,18})$")]


def lead_filters(
    actor: Reader,
    q: Annotated[str | None, Query(max_length=200)] = None,
    stage: str | None = None,
    source: str | None = None,
    owner_id: int | None = None,
    owner: OwnerQ = None,
    tag_id: int | None = None,
    crm_id: int | None = None,
    follow_up: FollowUpQ = None,
    not_contacted: bool = False,
    grade: GradeQ = None,
    quiet: bool = False,
) -> service.LeadFilters:
    """The lead list's filters, read the same way by the list, its total and its export.
    `owner` is "me", "none" (nobody's) or a person's id."""
    if owner == "me":
        owner_id = actor.user.id
    elif owner and owner != "none":
        owner_id = int(owner)
    return service.LeadFilters(
        search=(q or "").strip() or None,
        stage=stage,
        source=source,
        owner_id=owner_id,
        unassigned=owner == "none",
        tag_id=tag_id,
        crm_id=crm_id,
        follow_up=follow_up,
        not_contacted=not_contacted,
        grade=grade,
        quiet=quiet,
    )


LeadFiltersQ = Annotated[service.LeadFilters, Depends(lead_filters)]


@router.get("/leads/summary", response_model=schemas.LeadSummaryOut)
async def lead_summary(actor: Reader, db: Db, filters: LeadFiltersQ) -> schemas.LeadSummaryOut:
    return await service.lead_summary(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, filters
    )


@router.get("/leads", response_model=list[schemas.LeadOut])
async def leads(
    actor: Reader,
    db: Db,
    response: Response,
    filters: LeadFiltersQ,
    after_id: AfterId = 0,
    limit: Limit = 100,
    sort: LeadSortQ = None,
) -> list[schemas.LeadOut]:
    tid, uid, perms = actor.session.tenant_id, actor.user.id, actor.permissions
    rows = await service.list_leads(
        db, tid, uid, perms, after_id, limit, sort=sort, filters=filters
    )
    # The whole list's size, not this page's, so the page can say "26–50 of 1,240".
    response.headers["X-Total-Count"] = str(await service.count_leads(db, tid, uid, perms, filters))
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
    """Stages, sources and owners for the filter dropdowns, with how many leads each has —
    counted over the leads this person may see, not the page on screen."""
    from sqlalchemy import func

    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
    )

    async def counts(column: Any) -> dict[str, int]:
        rows = await db.execute(select(column, func.count()).where(*scope.leads()).group_by(column))
        return {str(value): int(n) for value, n in rows.all() if value is not None}

    stage_counts = await counts(Lead.stage)
    source_counts = await counts(Lead.source)
    owner_rows = (
        await db.execute(
            select(User.id, User.name, func.count(Lead.id))
            .select_from(Lead)
            .join(User, User.id == Lead.owner_id)
            .where(*scope.leads())
            .group_by(User.id, User.name)
            .order_by(User.name)
        )
    ).all()
    return {
        "stages": sorted(stage_counts),
        "sources": sorted(source_counts),
        "stageCounts": stage_counts,
        "sourceCounts": source_counts,
        "owners": [{"id": str(r[0]), "name": r[1], "count": int(r[2])} for r in owner_rows],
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
    lead_id: Identifier,
    data: schemas.NoteIn,
    actor: Writer,
    db: Db,
    response: Response,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=80)] = None,
) -> schemas.NoteOut:
    """With an Idempotency-Key, a retry of the same note returns it (200) instead of a second."""
    tenant_id = actor.session.tenant_id
    made: list[schemas.NoteOut] = []

    async def make() -> int:
        made.append(
            await service.add_note(db, tenant_id, actor.user.id, actor.permissions, lead_id, data)
        )
        return int(made[0].id)

    payload = {"leadId": lead_id, **data.model_dump(mode="json")}
    note_id, _ = await service.once_per_key(db, tenant_id, idempotency_key, "note", payload, make)
    if made:
        return made[0]
    response.status_code = 200
    return await service.note_of(db, tenant_id, note_id)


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


@router.post("/customers", response_model=schemas.ContactOut, status_code=201)
async def create_customer(
    data: schemas.CustomerIn,
    actor: Writer,
    db: Db,
    response: Response,
    idempotency_key: Annotated[str, Header(min_length=1, max_length=80)],
    crm_id: int | None = None,
) -> schemas.ContactOut:
    """Adds a customer by hand into the CRM chosen at the top. One key per dialog: a retry
    after a lost answer returns the same customer (200), never a second one."""
    customer, created = await service.create_customer(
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
    return customer


@router.get("/customers/summary", response_model=schemas.CustomerSummaryOut)
async def customer_summary(
    actor: Reader, db: Db, crm_id: int | None = None
) -> schemas.CustomerSummaryOut:
    return await service.customer_summary(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
    )


@dataclass(frozen=True)
class CustomerFilters:
    q: str | None
    filter: str
    crm_id: int | None
    owner_id: int | None
    unassigned: bool
    include_archived: bool
    tag_id: int | None
    has_deals: bool | None
    price_book_id: int | None = None


def customer_filters(
    actor: Reader,
    q: Annotated[str | None, Query(max_length=200)] = None,
    filter: Annotated[str, Query(pattern="^(all|active|won|needs_attention)$")] = "all",
    crm_id: int | None = None,
    owner_id: int | None = None,
    owner: OwnerQ = None,
    include_archived: bool = False,
    tag_id: int | None = None,
    has_deals: bool | None = None,
    price_book_id: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None,
) -> CustomerFilters:
    if owner == "me":
        owner_id = actor.user.id
    elif owner and owner != "none":
        owner_id = int(owner)
    return CustomerFilters(
        (q or "").strip() or None,
        filter,
        crm_id,
        owner_id,
        owner == "none",
        include_archived,
        tag_id,
        has_deals,
        price_book_id,
    )


CustomerFiltersQ = Annotated[CustomerFilters, Depends(customer_filters)]
CustomerSortQ = Annotated[str | None, Query(pattern="^(recent|name|value|follow_up)$")]


async def customer_rows(
    db: Any,
    actor: Actor,
    f: CustomerFilters,
    after_id: int,
    limit: int,
    sort: str | None,
    count_only: bool = False,
) -> Any:
    return await service.list_customers(
        db,
        actor.session.tenant_id,
        actor.user.id,
        actor.permissions,
        after_id,
        limit,
        f.q,
        f.filter,
        crm_id=f.crm_id,
        owner_id=f.owner_id,
        include_archived=f.include_archived,
        tag_id=f.tag_id,
        has_deals=f.has_deals,
        unassigned=f.unassigned,
        sort=sort,
        count_only=count_only,
        price_book_id=f.price_book_id,
    )


@router.get("/customers", response_model=list[schemas.CustomerListRow])
async def customers(
    actor: Reader,
    db: Db,
    response: Response,
    filters: CustomerFiltersQ,
    after_id: AfterId = 0,
    limit: Limit = 50,
    sort: CustomerSortQ = None,
) -> list[schemas.CustomerListRow]:
    rows: list[schemas.CustomerListRow] = await customer_rows(
        db, actor, filters, after_id, limit, sort
    )
    response.headers["X-Total-Count"] = str(
        await customer_rows(db, actor, filters, 0, 1, None, count_only=True)
    )
    return rows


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


@router.post("/contacts/bulk-tag", response_model=schemas.BulkResult)
async def contacts_bulk_tag(
    data: schemas.ContactBulkTagIn, actor: Writer, db: Db
) -> schemas.BulkResult:
    """Tag many customers at once; customers this person may not see are left alone."""
    done = 0
    for contact_id in dict.fromkeys(int(i) for i in data.contactIds):
        try:
            await ensure_visible(db, actor, "contact", contact_id)
        except ApiError:
            continue
        await tags.tag_contact(
            db, actor.session.tenant_id, actor.user.id, contact_id, int(data.tagId)
        )
        done += 1
    return schemas.BulkResult(affected=done)


@router.post("/contacts/bulk-stage", response_model=schemas.BulkResult)
async def contacts_bulk_stage(
    data: schemas.ContactBulkStageIn, actor: Writer, db: Db
) -> schemas.BulkResult:
    return await service.contact_bulk_stage(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, data
    )


def deal_filters(
    actor: Reader,
    q: Annotated[str | None, Query(max_length=200)] = None,
    stage: str | None = None,
    owner_id: int | None = None,
    owner: OwnerQ = None,
    crm_id: int | None = None,
    status: Annotated[str | None, Query(pattern="^(open|won|lost)$")] = None,
    stale: bool = False,
    closing: Annotated[str | None, Query(pattern="^(overdue|this_month|next_30)$")] = None,
    won_from: date | None = None,
    won_to: date | None = None,
    uninvoiced: bool = False,
) -> deals.DealFilters:
    if owner == "me":
        owner_id = actor.user.id
    elif owner and owner != "none":
        owner_id = int(owner)
    return deals.DealFilters(
        search=(q or "").strip() or None,
        stage=stage,
        owner_id=owner_id,
        unassigned=owner == "none",
        crm_id=crm_id,
        status=status,
        stale=stale,
        closing=closing,
        won_from=won_from,
        won_to=won_to,
        uninvoiced=uninvoiced,
    )


DealFiltersQ = Annotated[deals.DealFilters, Depends(deal_filters)]
DealSortQ = Annotated[str | None, Query(pattern="^(updated|newest|oldest|close|amount)$")]


@router.get("/deals", response_model=list[schemas.DealOut])
async def deals_list(
    actor: Reader,
    db: Db,
    response: Response,
    filters: DealFiltersQ,
    after_id: AfterId = 0,
    limit: Limit = 100,
    sort: DealSortQ = None,
) -> list[schemas.DealOut]:
    """Deals this person may see, recently changed first; the total is in X-Total-Count."""
    rows = await deals.list_deals(db, actor, after_id, limit, filters=filters, sort=sort)
    response.headers["X-Total-Count"] = str(await deals.count_deals(db, actor, filters))
    return rows


@router.get("/deals/board", response_model=list[schemas.DealStageTotal])
async def deals_board(actor: Reader, db: Db, filters: DealFiltersQ) -> list[schemas.DealStageTotal]:
    """Each stage's number of deals and their value, over every deal that matches the filters."""
    return await deals.board(db, actor, filters)


@router.post("/deals/bulk", response_model=schemas.DealBulkOut)
async def deals_bulk(data: schemas.DealBulkIn, actor: Writer, db: Db) -> schemas.DealBulkOut:
    return await deals.bulk(db, actor, data)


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


@router.get("/deals/{deal_id}/billing", response_model=schemas.DealBillingOut)
async def deal_billing(deal_id: Identifier, actor: Reader, db: Db) -> schemas.DealBillingOut:
    return await deals.billing(db, actor, deal_id)


@router.get("/deals/{deal_id}/events", response_model=list[schemas.DealEvent])
async def deal_events(
    deal_id: Identifier,
    actor: Reader,
    db: Db,
    before_id: Identifier | None = None,
    limit: Limit = 50,
) -> list[schemas.DealEvent]:
    return await deals.events(db, actor, deal_id, before_id, limit)


@router.get("/deals/{deal_id}/notes", response_model=list[schemas.NoteOut])
async def deal_notes(
    deal_id: Identifier, actor: Reader, db: Db, after_id: AfterId = 0, limit: Limit = 50
) -> list[schemas.NoteOut]:
    """The deal's notes, its lead's, and those on its customer as a whole (one store)."""
    from janus_api.crm import notes as note_store

    deal, lead, _contact, _owner = await deals.get(db, actor, deal_id)
    rows = await note_store.read(
        db,
        actor.session.tenant_id,
        note_store.concerning(
            deal_ids=[deal.id], lead_ids=[lead.id], customer_of=[lead.contact_id]
        ),
        after_id=after_id,
        limit=limit,
    )
    return [service.note_out(note, name) for note, name in rows]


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
    response: Response,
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
    browser_calls: bool = True,
) -> list[schemas.ActivityOut]:
    """A page of activities; X-Total-Count is how many match in all. `browser_calls=false`
    leaves out the tasks of recorded browser calls, which the Calls card lists as calls."""
    tid, uid, perms = actor.session.tenant_id, actor.user.id, actor.permissions
    filters = activities.ActivityFilters(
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
        browser_calls=browser_calls,
    )
    rows = await activities.activity_page(db, tid, uid, perms, filters, limit=limit, cursor=cursor)
    response.headers["X-Total-Count"] = str(
        await activities.count_activities(db, tid, uid, perms, filters)
    )
    return rows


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
    response: Response,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=80)] = None,
) -> schemas.ActivityOut:
    """With an Idempotency-Key, a retry of the same request returns the first activity (200)."""
    tenant_id = actor.session.tenant_id
    made: list[schemas.ActivityOut] = []

    async def make() -> int:
        made.append(
            await activities.create_activity(db, tenant_id, actor.user.id, actor.permissions, data)
        )
        return int(made[0].id)

    payload = data.model_dump(mode="json")
    activity_id, _ = await service.once_per_key(
        db, tenant_id, idempotency_key, "activity", payload, make
    )
    if made:
        return made[0]
    response.status_code = 200
    return await activities.get_one(db, tenant_id, actor.user.id, actor.permissions, activity_id)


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
) -> dict[str, Any]:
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
    response: Response,
    all: bool = False,
    status: products.ProductStatus | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    kind: products.ProductKind | None = None,
    # Without a limit, the active catalogue up to 500 items (what the quote and deal pickers use).
    limit: Annotated[int, Query(ge=1, le=500)] = 500,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> list[schemas.ProductOut]:
    """A page of the catalogue by name; X-Total-Count says how many match in all. `all=true`
    (older callers) is the same as status=all."""
    rows, total = await products.list_products(
        db,
        actor.session.tenant_id,
        status=status or ("all" if all else "active"),
        q=q,
        kind=kind,
        limit=limit,
        offset=offset,
    )
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.get("/products/summary", response_model=schemas.ProductSummaryOut)
async def product_summary(actor: Reader, db: Db) -> schemas.ProductSummaryOut:
    return await products.summary(db, actor.session.tenant_id)


@router.post("/products/bulk-active", response_model=schemas.ProductBulkActiveOut)
async def bulk_product_active(
    data: schemas.ProductBulkActiveIn, actor: PricingManager, db: Db
) -> schemas.ProductBulkActiveOut:
    updated = await products.set_active(
        db, actor.session.tenant_id, actor.user.id, [int(i) for i in data.ids], data.active
    )
    return schemas.ProductBulkActiveOut(updated=updated)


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


@router.get("/deals/{deal_id}/line-price", response_model=schemas.DealPriceOut)
async def deal_line_price(
    deal_id: Identifier,
    actor: Reader,
    db: Db,
    product_id: Annotated[int, Query(alias="productId", gt=0, le=2**63 - 1)],
    quantity: Annotated[Decimal, Query(gt=0, le=Decimal("1000000"))] = Decimal(1),
) -> schemas.DealPriceOut:
    """The price book price a new line of this product and quantity starts at on this deal."""
    return await deal_items.price_for_deal(db, actor, deal_id, product_id, quantity)


@router.post("/deals/{deal_id}/items/book-prices", response_model=list[schemas.DealItemOut])
async def reprice_deal_items(
    deal_id: Identifier, actor: Writer, db: Db
) -> list[schemas.DealItemOut]:
    """Every catalogue line takes the price book's price for its quantity again."""
    return await deal_items.reprice(db, actor, deal_id)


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
# Report scope (forecast and targets)
# ---------------------------------------------------------------------------


async def _report_scope(
    db: Db, actor: Actor, crm_id: int | None
) -> tuple[crm_access.CrmScope, CompanyCalendar]:
    """What this person may see, and the company's clock: the same for every dashboard figure."""
    tenant_id = actor.session.tenant_id
    scope = await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions, crm_id)
    return scope, await company_calendar(db, tenant_id)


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
# Lead scoring
# ---------------------------------------------------------------------------


@router.get("/leads/{lead_id}/score", response_model=schemas.LeadScoreOut)
async def lead_score(lead_id: Identifier, actor: Reader, db: Db) -> schemas.LeadScoreOut:
    await _visible_lead(db, actor, lead_id)
    return await scoring.get_lead_score(db, actor.session.tenant_id, lead_id)


@router.post("/leads/score-all", response_model=schemas.BulkScoreResult, status_code=202)
async def score_all_leads(actor: Admin, db: Db) -> schemas.BulkScoreResult:
    """Every open lead is rescored by the worker in the background; says how many."""
    queued = await background.rescore_all_later(db, actor.session.tenant_id)
    return schemas.BulkScoreResult(queued=queued)


# ---------------------------------------------------------------------------
# Sales forecasting & targets
# ---------------------------------------------------------------------------


async def _forecast_scope(
    db: Db, actor: Actor, crm_id: int | None
) -> tuple[crm_access.CrmScope, CompanyCalendar]:
    """The report scope, narrowed to the person's own deals unless they may see every forecast."""
    scope, calendar = await _report_scope(db, actor, crm_id)
    if "forecast:read_all" not in actor.permissions:
        scope = replace(scope, owners=[actor.user.id])
    return scope, calendar


@router.get("/forecast", response_model=schemas.ForecastOut)
async def get_forecast(
    actor: ForecastReader,
    db: Db,
    period: str = Query(pattern=r"^\d{4}-\d{2}$"),
    crm_id: int | None = None,
) -> schemas.ForecastOut:
    return await forecasting.get_forecast(
        db,
        *await _forecast_scope(db, actor, crm_id),
        period,
        pool={"leads:assign", "forecast:read_all"} <= set(actor.permissions),
    )


@router.get("/forecast/reps", response_model=list[schemas.RepAttainmentOut])
async def forecast_reps(
    actor: ForecastReader,
    db: Db,
    period: str = Query(pattern=r"^\d{4}-\d{2}$"),
    crm_id: int | None = None,
) -> list[schemas.RepAttainmentOut]:
    return await forecasting.rep_attainment(db, *await _forecast_scope(db, actor, crm_id), period)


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

# Only these open in the browser. Anything else a colleague uploaded (HTML, SVG, scripts)
# downloads as plain bytes, so it can never run on the Janus address.
INLINE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"}


@router.get("/attachments/{attachment_id}/file")
async def download_attachment(
    attachment_id: Identifier,
    actor: Reader,
    db: Db,
) -> Response:
    a = await attachments.get_attachment(db, actor.session.tenant_id, attachment_id)
    await ensure_visible(db, actor, a.entity_type, a.entity_id)
    if a.kind == "link":
        # A link has no file here; the screen opens its URL.
        return Response(status_code=404)
    full_path = os.path.join(attachments.UPLOAD_DIR, a.storage_key)
    if not os.path.exists(full_path):
        return Response(status_code=404)
    with open(full_path, "rb") as f:
        data = f.read()
    inline = a.content_type in INLINE_TYPES
    disposition = "inline" if inline else "attachment"
    name = quote(a.filename)
    return Response(
        content=data,
        media_type=a.content_type if inline else "application/octet-stream",
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{name}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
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
    "/attachments/{entity_type}/{entity_id}/links",
    response_model=schemas.AttachmentOut,
    status_code=201,
)
async def add_attachment_link(
    entity_type: str,
    entity_id: Identifier,
    data: schemas.AttachmentLinkIn,
    actor: Writer,
    db: Db,
) -> schemas.AttachmentOut:
    """A link to a document kept elsewhere, on a lead, deal or customer this person may see."""
    if entity_type not in {"customer", "lead", "deal", "contact"}:
        raise HTTPException(422, "entity_type must be one of customer, contact, deal, lead")
    await ensure_visible(db, actor, entity_type, entity_id)
    return await attachments.create_link(
        db, actor.session.tenant_id, actor.user.id, entity_type, entity_id, data
    )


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
async def get_template_variables() -> list[dict[str, Any]]:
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
# Web forms
# ---------------------------------------------------------------------------


@router.get("/web-forms", response_model=list[schemas.WebFormOut])
async def list_web_forms(
    actor: Reader,
    db: Db,
    crm_id: int | None = None,
) -> list[schemas.WebFormOut]:
    tenant_id = actor.session.tenant_id
    scope = await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions, crm_id)
    return await web_forms.list_forms(db, scope)


@router.post("/web-forms", response_model=schemas.WebFormOut, status_code=201)
async def create_web_form(
    data: schemas.WebFormIn,
    actor: SourcesManager,
    db: Db,
    crm_id: int | None = None,
) -> schemas.WebFormOut:
    # Its enquiries land in this workspace: one of this company's the person may use.
    await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
    )
    return await web_forms.create_form(
        db,
        actor.session.tenant_id,
        actor.user.id,
        data,
        crm_id=crm_id,
    )


async def _web_form(
    db: Db, actor: Actor, form_id: int, *, active_only: bool = False, change: bool = False
) -> WebForm:
    """A form by id, found only where its switch feeds a workspace the person may use (as the
    list is); `change` before changing it."""
    scope = await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions
    )
    return await web_forms.form_in_scope(db, scope, form_id, active_only=active_only, change=change)


@router.patch("/web-forms/{form_id}", response_model=schemas.WebFormOut)
async def update_web_form(
    form_id: Identifier,
    data: schemas.WebFormUpdate,
    actor: SourcesManager,
    db: Db,
) -> schemas.WebFormOut:
    return await web_forms.update_form(db, await _web_form(db, actor, form_id, change=True), data)


@router.delete("/web-forms/{form_id}", status_code=204)
async def delete_web_form(form_id: Identifier, actor: SourcesManager, db: Db) -> None:
    form = await _web_form(db, actor, form_id, active_only=True, change=True)
    await web_forms.update_form(db, form, schemas.WebFormUpdate(active=False))


@router.get("/web-forms/{form_id}/embed")
async def web_form_embed(form_id: Identifier, actor: SourcesManager, db: Db) -> dict[str, str]:
    return web_forms.embed(await _web_form(db, actor, form_id))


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


@router.get("/duplicates/scan", response_model=schemas.DuplicateScanOut)
async def duplicate_scan_status(actor: CompanyWide, db: Db) -> schemas.DuplicateScanOut:
    scanned_at, waiting = await background.duplicate_scan_status(db, actor.session.tenant_id)
    return schemas.DuplicateScanOut(scannedAt=scanned_at, scanning=waiting)


@router.post("/duplicates/scan", response_model=schemas.DuplicateScanOut, status_code=202)
async def scan_duplicates(actor: CompanyWide, db: Db) -> schemas.DuplicateScanOut:
    """Look for duplicate customers now; the worker does it within a few seconds."""
    await background.scan_duplicates_later(db, actor.session.tenant_id)
    scanned_at, _ = await background.duplicate_scan_status(db, actor.session.tenant_id)
    return schemas.DuplicateScanOut(scannedAt=scanned_at, scanning=True)


@router.get(
    "/duplicates/{entity_type}",
    response_model=list[schemas.DuplicateGroupOut],
)
async def find_entity_duplicates(
    entity_type: str,
    actor: CompanyWide,
    db: Db,
    response: Response,
    after_id: AfterId = 0,
    limit: Limit = 50,
) -> list[schemas.DuplicateGroupOut]:
    """A page of the groups to merge or dismiss; X-Total-Count says how many in all and
    X-Before-Count how many come before this page."""
    groups, total, before = await duplicates.find_duplicates(
        db, actor.session.tenant_id, entity_type, after_id, limit
    )
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Before-Count"] = str(before)
    return groups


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
    # A workspace this person may not open is "not found", as is who works in it.
    await crm_access.crm_scope(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id
    )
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


# ── Exports: every list as CSV or Excel, with its filters and the person's reach ──
ExportFormat = Annotated[str, Query(pattern="^(csv|xlsx)$")]


@router.get("/crm/people", response_model=list[schemas.OwnerChoice])
async def people(actor: Reader, db: Db) -> list[schemas.OwnerChoice]:
    """Who this person may hand work to or choose as an owner: themselves and their team, or
    everyone for people who see every lead. The same reach the server checks on saving."""
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    reach = await service.visible_owners(db, tenant_id, user_id, actor.permissions)
    return [
        schemas.OwnerChoice(user_id=str(found), name=name)
        for found, name, _email in await org_service.active_people(db, tenant_id)
        if reach is None or found in reach
    ]


@router.get("/crm/exports/leads")
async def export_leads(
    actor: Reader,
    db: Db,
    filters: LeadFiltersQ,
    format: ExportFormat = "csv",
    sort: LeadSortQ = None,
) -> Any:
    tid, uid, perms = actor.session.tenant_id, actor.user.id, actor.permissions

    async def page(cursor: str | None, n: int) -> tuple[list[Any], str | None]:
        rows = await service.list_leads(
            db, tid, uid, perms, int(cursor or 0), n, sort=sort, filters=filters
        )
        return rows, rows[-1].id if len(rows) == n else None

    return await exports.respond(
        db,
        actor,
        "leads",
        format,
        exports.LEAD_COLUMNS,
        page,
        vars(service.applied_lead_filters(filters)),
    )


@router.get("/crm/exports/deals")
async def export_deals(
    actor: Reader,
    db: Db,
    filters: DealFiltersQ,
    format: ExportFormat = "csv",
    sort: DealSortQ = None,
) -> Any:
    async def page(cursor: str | None, n: int) -> tuple[list[Any], str | None]:
        rows = await deals.list_deals(db, actor, int(cursor or 0), n, filters=filters, sort=sort)
        return rows, rows[-1].id if len(rows) == n else None

    return await exports.respond(
        db, actor, "deals", format, exports.DEAL_COLUMNS, page, vars(filters)
    )


@router.get("/crm/exports/customers")
async def export_customers(
    actor: Reader,
    db: Db,
    filters: CustomerFiltersQ,
    format: ExportFormat = "csv",
    sort: CustomerSortQ = None,
) -> Any:
    async def page(cursor: str | None, n: int) -> tuple[list[Any], str | None]:
        rows = await customer_rows(db, actor, filters, int(cursor or 0), n, sort)
        return rows, rows[-1].contactId if len(rows) == n else None

    return await exports.respond(
        db, actor, "customers", format, exports.CUSTOMER_COLUMNS, page, vars(filters)
    )


@router.get("/crm/exports/activities")
async def export_activities(
    actor: Reader,
    db: Db,
    format: ExportFormat = "csv",
    scope: Annotated[str, Query(pattern="^(mine|team|all)$")] = "mine",
    bucket: str | None = None,
    assignee_id: Identifier | None = None,
    crm_id: int | None = None,
    kind: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> Any:
    async def page(cursor: str | None, n: int) -> tuple[list[Any], str | None]:
        rows = await activities.list_activities(
            db,
            actor.session.tenant_id,
            actor.user.id,
            actor.permissions,
            scope=scope,
            bucket=bucket,
            assignee_id=assignee_id,
            kind=kind,
            crm_id=crm_id,
            q=q,
            limit=n,
            cursor=cursor,
        )
        if len(rows) < n:
            return rows, None
        last = rows[-1]
        stamp = last.completedAt if bucket == "done" else last.dueAt
        return rows, f"{stamp.isoformat() if stamp else 'null'},{last.id}"

    filters = {
        "scope": scope,
        "bucket": bucket,
        "assignee": assignee_id,
        "crm": crm_id,
        "kind": kind,
        "q": q,
    }
    return await exports.respond(
        db, actor, "activities", format, exports.ACTIVITY_COLUMNS, page, filters
    )


@router.get("/crm/exports/quotes")
async def export_quotes(
    actor: Reader,
    db: Db,
    format: ExportFormat = "csv",
    status: str | None = None,
    q: Annotated[str, Query(max_length=80)] = "",
    owner: Annotated[str | None, Query(pattern=r"^(me|\d{1,18})$")] = None,
) -> Any:
    from janus_api.crm import quotes

    async def page(cursor: str | None, n: int) -> tuple[list[Any], str | None]:
        found = await quotes.list_quotes(
            db,
            actor,
            quotes.ListFilters(
                status=status, q=q, owner=owner, limit=min(n, 100), cursor=int(cursor or 0)
            ),
        )
        return found.items, found.nextCursor

    filters = {"status": status, "q": q, "owner": owner}
    return await exports.respond(db, actor, "quotes", format, exports.QUOTE_COLUMNS, page, filters)
