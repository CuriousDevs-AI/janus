"""The public REST API, version 1: /public/v1, signed in with a company API key.

A separate application mounted on the main one, so it has its own OpenAPI document and docs page
(/public/v1/docs) that show only what a key can call, and so no in-app route ever accepts a key.
Each route asks for one scope and then calls the same CRM code the app uses, as the key's
principal (developers/keys.py): the same validation, duplicate checks, visibility and events.

- Lists page with an opaque `cursor`: pass the `nextCursor` of one page to get the next; null
  means the last page. `limit` is 1–100 (25 by default).
- Writes take an optional `Idempotency-Key` header: a retry with the same key returns the record
  made the first time (200) instead of a second one.
- Errors are `{"error": {"code", "message"}}` with the HTTP status, as in the app.
"""

import base64
import binascii
from typing import Annotated, Any, Generic, TypeVar
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from janus_api.audit.service import record
from janus_api.core.deps import Db, request_ip
from janus_api.core.errors import ApiError, install_errors
from janus_api.crm import deals, schemas, service
from janus_api.developers import keys

Row = TypeVar("Row")

app = FastAPI(
    title="Janus public API",
    version="1.0.0",
    description=(
        "Read and write your company's CRM records from your own systems. Send your API key as "
        "`Authorization: Bearer janus_sk_...`. Make keys in Janus under Business → Developers."
    ),
    docs_url="/docs",
    redoc_url=None,
    openapi_url="/openapi.json",
)
install_errors(app)

Id = Annotated[int, Path(gt=0, le=2**63 - 1)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=40, description="nextCursor from the last page")]
IdempotencyKey = Annotated[str | None, Header(min_length=1, max_length=80)]


class Page(BaseModel, Generic[Row]):  # noqa: UP046 - pydantic generic model
    data: list[Row]
    nextCursor: str | None


def _cursor(value: str | None) -> int:
    if not value:
        return 0
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
        kind, _, number = decoded.partition(":")
        if kind != "after" or not number.isdigit():
            raise ValueError
        return int(number)
    except (ValueError, binascii.Error, UnicodeDecodeError) as error:
        raise ApiError("invalid_cursor", "That cursor is not one Janus gave out.", 422) from error


def _next(rows: list[Any], limit: int, id_of: Any) -> str | None:
    if len(rows) < limit or not rows:
        return None
    return base64.urlsafe_b64encode(f"after:{id_of(rows[-1])}".encode()).decode().rstrip("=")


def scope(name: str) -> Any:
    async def check(request: Request, db: Db) -> keys.KeyPrincipal:
        principal = await keys.authenticate(db, request)
        if name not in principal.scopes:
            raise ApiError(
                "insufficient_scope", f"This API key does not have the {name} scope.", 403
            )
        return principal

    return check


Principal = keys.KeyPrincipal


def _audit(db: Db, key: Principal, request: Request, action: str, record_id: str) -> None:
    record(
        db,
        action,
        tenant_id=key.tenant_id,
        user_id=key.actor.user.id,
        ip=request_ip(request),
        details={"record_id": record_id, "api_key": key.name, "api_key_id": key.key_id},
    )


def _args(key: Principal) -> tuple[Any, int, int, list[str]]:
    a = key.actor
    return a, a.session.tenant_id, a.user.id, a.permissions


# --- Leads ----------------------------------------------------------------------------------------


@app.get("/leads", response_model=Page[schemas.LeadOut], tags=["Leads"])
async def list_leads(
    key: Annotated[Principal, Depends(scope("leads:read"))],
    db: Db,
    cursor: Cursor = None,
    limit: Limit = 25,
    stage: Annotated[str | None, Query(max_length=30)] = None,
    source: Annotated[str | None, Query(max_length=30)] = None,
    owner_id: Annotated[int | None, Query(gt=0)] = None,
    q: Annotated[str | None, Query(max_length=200, description="Name, phone or email")] = None,
) -> Any:
    """Leads, newest first."""
    _a, tid, uid, perms = _args(key)
    filters = service.LeadFilters(
        search=(q or "").strip() or None, stage=stage, source=source, owner_id=owner_id
    )
    rows = await service.list_leads(
        db, tid, uid, perms, _cursor(cursor), limit, sort="newest", filters=filters
    )
    return Page[schemas.LeadOut](data=rows, nextCursor=_next(rows, limit, lambda r: r.id))


@app.get("/leads/{lead_id}", response_model=schemas.LeadOut, tags=["Leads"])
async def get_lead(
    lead_id: Id, key: Annotated[Principal, Depends(scope("leads:read"))], db: Db
) -> Any:
    _a, tid, uid, perms = _args(key)
    return await service.get_lead(db, tid, uid, perms, lead_id)


class LeadIn(schemas.ManualLeadIn):
    model_config = ConfigDict(extra="forbid")


@app.post("/leads", response_model=schemas.LeadOut, status_code=201, tags=["Leads"])
async def create_lead(
    data: LeadIn,
    key: Annotated[Principal, Depends(scope("leads:write"))],
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """Adds a lead (a phone number or an email is needed). A customer with active leads is
    refused with 409 `duplicate_contact_leads` unless `skipDuplicateCheck` is true."""
    _a, tid, uid, perms = _args(key)
    lead, created = await service.create_manual_lead(
        db,
        tid,
        uid,
        perms,
        data,
        f"api:{key.key_id}:{idempotency_key or uuid4().hex}",
        source="api",
        source_label=key.label[:120],
    )
    if created:
        _audit(db, key, request, "api.lead_created", lead.id)
    else:
        response.status_code = 200
    return lead


@app.patch("/leads/{lead_id}", response_model=schemas.LeadOut, tags=["Leads"])
async def update_lead(
    lead_id: Id,
    data: schemas.LeadUpdate,
    key: Annotated[Principal, Depends(scope("leads:write"))],
    db: Db,
    request: Request,
) -> Any:
    """Changes only the fields sent."""
    _a, tid, uid, perms = _args(key)
    lead = await service.update_lead(db, tid, uid, perms, lead_id, data)
    _audit(db, key, request, "api.lead_updated", lead.id)
    return lead


# --- Deals ----------------------------------------------------------------------------------------


@app.get("/deals", response_model=Page[schemas.DealOut], tags=["Deals"])
async def list_deals(
    key: Annotated[Principal, Depends(scope("deals:read"))],
    db: Db,
    cursor: Cursor = None,
    limit: Limit = 25,
    stage: Annotated[str | None, Query(max_length=30)] = None,
    status: Annotated[str | None, Query(pattern="^(open|won|lost)$")] = None,
    owner_id: Annotated[int | None, Query(gt=0)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> Any:
    """Deals, newest first."""
    filters = deals.DealFilters(
        search=(q or "").strip() or None, stage=stage, status=status, owner_id=owner_id
    )
    rows = await deals.list_deals(
        db, key.actor, _cursor(cursor), limit, filters=filters, sort="newest"
    )
    return Page[schemas.DealOut](data=rows, nextCursor=_next(rows, limit, lambda r: r.id))


@app.get("/deals/{deal_id}", response_model=schemas.DealOut, tags=["Deals"])
async def get_deal(
    deal_id: Id, key: Annotated[Principal, Depends(scope("deals:read"))], db: Db
) -> Any:
    return deals.output(*await deals.get(db, key.actor, deal_id))


class DealIn(schemas.DealValues):
    leadId: str = Field(pattern=r"^\d{1,18}$", description="The lead this deal comes from")


class DealPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    amount: Any = Field(default=None, description="In rupees, such as 125000.50")
    stage: str | None = None
    expectedCloseAt: str | None = None
    lostCategory: str | None = None
    lostReason: str | None = None
    version: int | None = Field(
        default=None, ge=1, description="Send the version you read to refuse a lost update"
    )


@app.post("/deals", response_model=schemas.DealOut, status_code=201, tags=["Deals"])
async def create_deal(
    data: DealIn,
    key: Annotated[Principal, Depends(scope("deals:write"))],
    db: Db,
    request: Request,
) -> Any:
    """Makes a deal from a lead (the lead becomes converted). A lead has one deal: asking again
    returns it."""
    values = schemas.DealValues.model_validate(data.model_dump(exclude={"leadId"}))
    deal = await deals.create(db, key.actor, int(data.leadId), values)
    _audit(db, key, request, "api.deal_created", deal.id)
    return deal


@app.patch("/deals/{deal_id}", response_model=schemas.DealOut, tags=["Deals"])
async def update_deal(
    deal_id: Id,
    data: DealPatch,
    key: Annotated[Principal, Depends(scope("deals:write"))],
    db: Db,
    request: Request,
) -> Any:
    """Changes only the fields sent: moving `stage` to won or lost closes the deal (lost needs a
    `lostCategory`)."""
    deal, _lead, _contact, _owner = await deals.get(db, key.actor, deal_id)
    sent = data.model_dump(exclude_unset=True)
    current: dict[str, Any] = {
        "name": deal.name,
        "amount": deal.amount,
        "stage": deal.stage,
        "expectedCloseAt": deal.expected_close_at,
        "lostCategory": deal.lost_category,
        "lostReason": deal.lost_reason or "",
        "version": deal.version,
    }
    if sent.get("stage") and sent["stage"] != "lost":
        current["lostCategory"], current["lostReason"] = None, ""
    merged = {**current, **{k: v for k, v in sent.items() if v is not None or k != "version"}}
    if merged.get("version") is None:
        merged["version"] = deal.version
    try:
        update = schemas.DealUpdate.model_validate(merged)
    except ValueError as error:
        raise ApiError("validation_error", "Check the deal's fields.", 422) from error
    out = await deals.update(db, key.actor, deal_id, update)
    _audit(db, key, request, "api.deal_updated", out.id)
    return out


# --- Customers ------------------------------------------------------------------------------------


@app.get("/customers", response_model=Page[schemas.CustomerListRow], tags=["Customers"])
async def list_customers(
    key: Annotated[Principal, Depends(scope("customers:read"))],
    db: Db,
    cursor: Cursor = None,
    limit: Limit = 25,
    q: Annotated[str | None, Query(max_length=200, description="Name, phone or email")] = None,
    owner_id: Annotated[int | None, Query(gt=0)] = None,
    include_archived: bool = False,
) -> Any:
    """Customers, by name."""
    _a, tid, uid, perms = _args(key)
    rows = await service.list_customers(
        db,
        tid,
        uid,
        perms,
        _cursor(cursor),
        limit,
        (q or "").strip() or None,
        "all",
        owner_id=owner_id,
        include_archived=include_archived,
        sort="name",
    )
    return Page[schemas.CustomerListRow](
        data=rows, nextCursor=_next(rows, limit, lambda r: r.contactId)
    )


@app.get("/customers/{customer_id}", response_model=schemas.ContactOut, tags=["Customers"])
async def get_customer(
    customer_id: Id, key: Annotated[Principal, Depends(scope("customers:read"))], db: Db
) -> Any:
    _a, tid, uid, perms = _args(key)
    return await service.get_contact(db, tid, uid, perms, customer_id)


@app.post("/customers", response_model=schemas.ContactOut, status_code=201, tags=["Customers"])
async def create_customer(
    data: schemas.CustomerIn,
    key: Annotated[Principal, Depends(scope("customers:write"))],
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """Adds a customer the team already deals with (a name and a phone number or an email)."""
    _a, tid, uid, perms = _args(key)
    customer, created = await service.create_customer(
        db, tid, uid, perms, data, f"api:{key.key_id}:{idempotency_key or uuid4().hex}"
    )
    if created:
        _audit(db, key, request, "api.customer_created", customer.id)
    else:
        response.status_code = 200
    return customer


@app.patch("/customers/{customer_id}", response_model=schemas.ContactOut, tags=["Customers"])
async def update_customer(
    customer_id: Id,
    data: schemas.ContactUpdate,
    key: Annotated[Principal, Depends(scope("customers:write"))],
    db: Db,
    request: Request,
) -> Any:
    """Changes only the fields sent; a field sent as null is cleared."""
    _a, tid, uid, perms = _args(key)
    customer = await service.update_contact(db, tid, uid, perms, customer_id, data)
    _audit(db, key, request, "api.customer_updated", customer.id)
    return customer
