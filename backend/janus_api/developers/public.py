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
- A key acts as the admin who made it, field access included: a field their role hides
  (crm/field_security.py) is left out of every answer, and one it makes read-only cannot be
  changed, exactly as on their screen.
"""

import base64
import binascii
import hashlib
import json
from datetime import date, timedelta
from typing import Annotated, Any, Generic, Literal, TypeVar
from uuid import uuid4

from fastapi import Body, Depends, FastAPI, Header, Path, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from janus_api.audit.service import record
from janus_api.core.deps import Db, request_ip
from janus_api.core.errors import ApiError, install_errors
from janus_api.core.ids import IdText
from janus_api.core.security import now
from janus_api.crm import activities, deals, quotes, quotes_doc, quotes_send, schemas, service
from janus_api.crm import field_security as fs
from janus_api.crm import quote_schemas as qs
from janus_api.crm.quotes_router import _pdf
from janus_api.developers import keys
from janus_api.developers.models import DeveloperIdempotency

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
# Every route applies the field access of the person the key acts for (crm/field_security.py).
app.router.route_class = fs.FieldSecureRoute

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
        # A key never does more than the person it acts for may do in the app today.
        if keys.scope_permission(name) not in principal.actor.permissions:
            raise ApiError(
                "insufficient_scope",
                f"The person who made this API key may no longer use {name} in Janus.",
                403,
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
    """Adds a lead (a phone number or an email is needed). A customer with open leads is
    refused with 409 `duplicate_contact_leads` unless `skipDuplicateCheck` is true. A returning
    customer (no open leads) gets a new lead; their stored name and company are kept, and the
    name or company sent only fills what is empty."""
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
        machine=True,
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
    await fs.check_write(db, key.actor, fs.current(), update, {"deal_id": deal_id})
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


# Named contact_id inside (what the field-access check knows), customer_id in the address.
CustomerId = Annotated[int, Path(alias="customer_id", gt=0, le=2**63 - 1)]


@app.get("/customers/{customer_id}", response_model=schemas.ContactOut, tags=["Customers"])
async def get_customer(
    contact_id: CustomerId, key: Annotated[Principal, Depends(scope("customers:read"))], db: Db
) -> Any:
    _a, tid, uid, perms = _args(key)
    return await service.get_contact(db, tid, uid, perms, contact_id)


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
    contact_id: CustomerId,
    data: schemas.ContactUpdate,
    key: Annotated[Principal, Depends(scope("customers:write"))],
    db: Db,
    request: Request,
) -> Any:
    """Changes only the fields sent; a field sent as null is cleared."""
    _a, tid, uid, perms = _args(key)
    customer = await service.update_contact(db, tid, uid, perms, contact_id, data)
    _audit(db, key, request, "api.customer_updated", customer.id)
    return customer


# --- Idempotent writes ----------------------------------------------------------------------------
# Tasks and quotes keep no key of their own, so a key's write with an Idempotency-Key is noted
# here with its answer: a retry with the same key and the same request gets that answer again
# (200) instead of a second task, quote or email. The same key with a different request is
# refused. Answers are kept for a day.


def _fingerprint(*parts: Any) -> str:
    raw = json.dumps(jsonable_encoder(parts), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


async def _claim(
    db: Db, key: Principal, action: str, idempotency_key: str | None, *parts: Any
) -> tuple[int | None, DeveloperIdempotency | None]:
    """(the new row to fill in, or the earlier answer to give again). Neither without a key."""
    if not idempotency_key:
        return None, None
    await db.execute(
        delete(DeveloperIdempotency).where(
            DeveloperIdempotency.tenant_id == key.tenant_id,
            DeveloperIdempotency.key_id == key.key_id,
            DeveloperIdempotency.created_at < now() - timedelta(days=1),
        )
    )
    fingerprint = _fingerprint(*parts)
    # A second request with this key waits here until the first commits, then finds its answer.
    row_id = await db.scalar(
        insert(DeveloperIdempotency)
        .values(
            tenant_id=key.tenant_id,
            key_id=key.key_id,
            action=action,
            idempotency_key=idempotency_key,
            request_hash=fingerprint,
        )
        .on_conflict_do_nothing(constraint="uq_developer_idempotency_key")
        .returning(DeveloperIdempotency.id)
    )
    if row_id is not None:
        return int(row_id), None
    earlier = await db.scalar(
        select(DeveloperIdempotency).where(
            DeveloperIdempotency.tenant_id == key.tenant_id,
            DeveloperIdempotency.key_id == key.key_id,
            DeveloperIdempotency.action == action,
            DeveloperIdempotency.idempotency_key == idempotency_key,
        )
    )
    if earlier is None or earlier.response is None:
        raise ApiError(
            "idempotency_in_progress",
            "A request with this Idempotency-Key is still running. Try again in a moment.",
            409,
        )
    if earlier.request_hash != fingerprint:
        raise ApiError(
            "idempotency_key_reused",
            "This Idempotency-Key was used for a different request. Use a new key.",
            422,
        )
    return None, earlier


async def _keep(db: Db, row_id: int | None, status_code: int, answer: Any) -> None:
    if row_id is None:
        return
    row = await db.get(DeveloperIdempotency, row_id)
    if row is not None:
        row.status_code, row.response = status_code, jsonable_encoder(answer)
        await db.flush()


# --- Tasks and activities ------------------------------------------------------------------------


def _task_cursor(value: str | None) -> str | None:
    if not value:
        return None
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
    except (ValueError, binascii.Error, UnicodeDecodeError) as error:
        raise ApiError("invalid_cursor", "That cursor is not one Janus gave out.", 422) from error
    kind, _, rest = decoded.partition(":")
    if kind != "task" or not rest:
        raise ApiError("invalid_cursor", "That cursor is not one Janus gave out.", 422)
    return rest


def _task_next(rows: list[schemas.ActivityOut], limit: int, done: bool | None) -> str | None:
    if len(rows) < limit or not rows:
        return None
    last = rows[-1]
    stamp = last.completedAt if done else last.dueAt
    raw = f"task:{stamp.isoformat() if stamp else 'null'},{last.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


@app.get("/tasks", response_model=Page[schemas.ActivityOut], tags=["Tasks"])
async def list_tasks(
    key: Annotated[Principal, Depends(scope("tasks:read"))],
    db: Db,
    cursor: Annotated[str | None, Query(max_length=120, description="nextCursor")] = None,
    limit: Limit = 25,
    assignee_id: Annotated[int | None, Query(gt=0)] = None,
    due_from: Annotated[date | None, Query(description="Due on or after this day (IST)")] = None,
    due_to: Annotated[date | None, Query(description="Due on or before this day (IST)")] = None,
    done: Annotated[bool | None, Query(description="true: done; false: still to do")] = None,
    lead_id: Annotated[int | None, Query(gt=0)] = None,
    deal_id: Annotated[int | None, Query(gt=0)] = None,
    customer_id: Annotated[int | None, Query(gt=0)] = None,
    kind: Annotated[schemas.ActivityKind | None, Query()] = None,
) -> Any:
    """Tasks, calls, meetings and other activities the key's maker can see: soonest due first
    (done ones: latest done first)."""
    _a, tid, uid, perms = _args(key)
    bucket = None if done is None else ("done" if done else "open")
    rows = await activities.list_activities(
        db,
        tid,
        uid,
        perms,
        scope="all",
        bucket=bucket,
        from_date=activities.ist_day_start(due_from) if due_from else None,
        to_date=activities.ist_day_start(due_to + timedelta(days=1)) if due_to else None,
        assignee_id=assignee_id,
        contact_id=customer_id,
        lead_id=lead_id,
        deal_id=deal_id,
        kind=kind,
        limit=limit,
        cursor=_task_cursor(cursor),
    )
    return Page[schemas.ActivityOut](data=rows, nextCursor=_task_next(rows, limit, done))


TaskId = Annotated[int, Path(alias="task_id", gt=0, le=2**63 - 1)]


@app.get("/tasks/{task_id}", response_model=schemas.ActivityOut, tags=["Tasks"])
async def get_task(
    activity_id: TaskId, key: Annotated[Principal, Depends(scope("tasks:read"))], db: Db
) -> Any:
    _a, tid, uid, perms = _args(key)
    return await activities.get_one(db, tid, uid, perms, activity_id)


@app.post("/tasks", response_model=schemas.ActivityOut, status_code=201, tags=["Tasks"])
async def create_task(
    data: schemas.ActivityIn,
    key: Annotated[Principal, Depends(scope("tasks:write"))],
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """Adds a to-do (`kind` "task"), or logs a call, meeting or note with `done` true. Anything
    but a task needs a `contactId` (the customer). It is assigned to the key's maker unless
    `assignedTo` says who."""
    row_id, earlier = await _claim(db, key, "task.create", idempotency_key, data)
    if earlier is not None:
        response.status_code = 200
        return earlier.response
    _a, tid, uid, perms = _args(key)
    task = await activities.create_activity(db, tid, uid, perms, data)
    _audit(db, key, request, "api.task_created", task.id)
    await _keep(db, row_id, 201, task)
    return task


@app.patch("/tasks/{task_id}", response_model=schemas.ActivityOut, tags=["Tasks"])
async def update_task(
    activity_id: TaskId,
    data: schemas.ActivityUpdate,
    key: Annotated[Principal, Depends(scope("tasks:write"))],
    db: Db,
    request: Request,
) -> Any:
    """Changes only the fields sent; `dueAt`, `assignedTo`, `remindAt` or `contactId` sent as
    null is cleared."""
    _a, tid, uid, perms = _args(key)
    task = await activities.update_activity(db, tid, uid, perms, activity_id, data)
    _audit(db, key, request, "api.task_updated", task.id)
    return task


@app.post("/tasks/{task_id}/complete", response_model=schemas.ActivityOut, tags=["Tasks"])
async def complete_task(
    activity_id: TaskId,
    key: Annotated[Principal, Depends(scope("tasks:write"))],
    db: Db,
    request: Request,
    data: Annotated[schemas.ActivityCompleteIn | None, Body()] = None,
) -> Any:
    """Marks it done, with an optional `outcome` and `note`. A task already done is 409
    `already_completed`. Sends the `task.completed` webhook."""
    _a, tid, uid, perms = _args(key)
    task = await activities.complete_activity(
        db, tid, uid, perms, activity_id, data or schemas.ActivityCompleteIn()
    )
    _audit(db, key, request, "api.task_completed", task.id)
    return task


# --- Quotes ---------------------------------------------------------------------------------------


@app.get("/quotes", response_model=Page[qs.QuoteOut], tags=["Quotes"])
async def list_quotes(
    key: Annotated[Principal, Depends(scope("quotes:read"))],
    db: Db,
    cursor: Cursor = None,
    limit: Limit = 25,
    deal_id: Annotated[int | None, Query(gt=0)] = None,
    status: Annotated[qs.QuoteStatus | None, Query()] = None,
    q: Annotated[str, Query(max_length=80, description="Number, title, customer or deal")] = "",
) -> Any:
    """Quotes with their lines and totals, newest first."""
    page = await quotes.list_quotes(
        db,
        key.actor,
        quotes.ListFilters(
            deal_id=deal_id, status=status, q=q, limit=limit, cursor=_cursor(cursor)
        ),
    )
    following = (
        base64.urlsafe_b64encode(f"after:{page.nextCursor}".encode()).decode().rstrip("=")
        if page.nextCursor
        else None
    )
    return Page[qs.QuoteOut](data=page.items, nextCursor=following)


QuoteId = Annotated[int, Path(alias="quote_id", gt=0, le=2**63 - 1)]


@app.get("/quotes/{quote_id}", response_model=qs.QuoteOut, tags=["Quotes"])
async def get_quote(
    quote_id: QuoteId, key: Annotated[Principal, Depends(scope("quotes:read"))], db: Db
) -> Any:
    """One quote: its lines, GST split, totals, approval state and what can be done next."""
    return await quotes.get_quote(db, key.actor, quote_id)


class QuoteIn(qs.QuoteCreateIn):
    dealId: IdText = Field(description="The deal to quote for: its Pricing lines become the quote")


@app.post("/quotes", response_model=qs.QuoteOut, status_code=201, tags=["Quotes"])
async def create_quote(
    data: QuoteIn,
    key: Annotated[Principal, Depends(scope("quotes:write"))],
    db: Db,
    request: Request,
    response: Response,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """Drafts a quote from an open deal's line items, priced with GST and your price books, the
    same as Create quote on the deal. A discount above the owner's limit needs approval in Janus
    before the quote can be sent."""
    row_id, earlier = await _claim(db, key, "quote.create", idempotency_key, data)
    if earlier is not None:
        response.status_code = 200
        return earlier.response
    values = qs.QuoteCreateIn.model_validate(data.model_dump(exclude={"dealId"}))
    quote = await quotes.create_quote(db, key.actor, int(data.dealId), values)
    _audit(db, key, request, "api.quote_created", quote.id)
    await _keep(db, row_id, 201, quote)
    return quote


class QuotePatch(BaseModel):
    """Only what is sent changes. `lines`, when sent, replace all the draft's lines."""

    model_config = ConfigDict(extra="forbid")
    lockVersion: int | None = Field(
        default=None, description="Send the lockVersion you read to refuse a lost update"
    )
    title: str | None = Field(default=None, max_length=200)
    validUntil: date | None = None
    notes: qs.Text | None = None
    terms: qs.Text | None = None
    paymentTerms: qs.Text | None = None
    deliveryTerms: qs.Text | None = None
    supplyType: qs.SupplyType | None = None
    sameState: bool | None = None
    billTo: qs.PartyIn | None = None
    shipTo: qs.PartyIn | None = None
    quoteDiscount: qs.Money | None = None
    lines: list[qs.QuoteLineIn] | None = Field(default=None, min_length=1, max_length=100)


_PARTY = ("name", "company", "address", "city", "state", "pin", "gstin", "email", "phone")
_LINE = (
    "kind",
    "productId",
    "description",
    "details",
    "hsn",
    "unit",
    "quantity",
    "unitPrice",
    "discountKind",
    "discountValue",
    "gstRate",
)


def _party(party: qs.PartyOut | None) -> dict[str, Any] | None:
    return None if party is None else {k: getattr(party, k) for k in _PARTY}


@app.patch("/quotes/{quote_id}", response_model=qs.QuoteOut, tags=["Quotes"])
async def update_quote(
    quote_id: QuoteId,
    data: QuotePatch,
    key: Annotated[Principal, Depends(scope("quotes:write"))],
    db: Db,
    request: Request,
) -> Any:
    """Changes a draft: its lines, discount, validity, terms or parties. Totals, GST and the
    approval a discount needs are worked out again. A sent quote is 409 `quote_not_draft`."""
    current = await quotes.get_quote(db, key.actor, quote_id)
    merged: dict[str, Any] = {
        "lockVersion": current.lockVersion,
        "title": current.title,
        "validUntil": current.validUntil,
        "notes": current.notes,
        "terms": current.terms,
        "paymentTerms": current.paymentTerms,
        "deliveryTerms": current.deliveryTerms,
        "supplyType": current.supplyType,
        "posStateCode": current.posStateCode,
        "sameState": current.sameState,
        "billTo": _party(current.billTo),
        "shipTo": _party(current.shipTo),
        "quoteDiscount": current.quoteDiscount,
        "lines": [{k: getattr(line, k) for k in _LINE} for line in current.items],
    }
    sent = data.model_dump(exclude_unset=True)
    if sent.get("lockVersion") is None:
        sent.pop("lockVersion", None)
    if sent.get("billTo") is not None or sent.get("shipTo") is not None:
        merged["posStateCode"] = None  # worked out again from the new address
    merged.update(sent)
    try:
        update = qs.QuoteUpdateIn.model_validate(merged)
    except ValueError as error:
        raise ApiError("validation_error", "Check the quote's fields.", 422) from error
    await fs.check_write(db, key.actor, fs.current(), update, {"quote_id": quote_id})
    quote = await quotes.update_quote(db, key.actor, quote_id, update)
    _audit(db, key, request, "api.quote_updated", quote.id)
    return quote


class QuoteSendIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["email", "manual"] = Field(
        default="email",
        description="email: from a connected inbox, with the link and PDF; manual: just the link",
    )
    numberId: IdText | None = Field(
        default=None, description="The email inbox to send from; the first connected one if not"
    )
    subject: str = Field(default="", max_length=300)
    message: str = Field(default="", max_length=4000)
    note: str = Field(default="", max_length=500)


@app.post("/quotes/{quote_id}/send", response_model=qs.SendOut, tags=["Quotes"])
async def send_quote(
    quote_id: QuoteId,
    key: Annotated[Principal, Depends(scope("quotes:write"))],
    db: Db,
    request: Request,
    data: Annotated[QuoteSendIn | None, Body()] = None,
    idempotency_key: IdempotencyKey = None,
) -> Any:
    """Freezes this version and emails the customer the quote's link and PDF from your connected
    inbox (`channel` "manual" only makes the link, for you to share). The same checks as in
    Janus apply: HSN codes, validity, a pending discount approval, do-not-contact."""
    data = data or QuoteSendIn()
    row_id, earlier = await _claim(db, key, "quote.send", idempotency_key, quote_id, data)
    if earlier is not None:
        return earlier.response
    number_id = data.numberId
    if data.channel == "email" and not number_id:
        options = await quotes_send.send_options(db, key.actor, quote_id)
        inbox = next((c for c in options.channels if c.channel == "email" and c.ready), None)
        if inbox is None:
            raise ApiError(
                "no_email_inbox",
                "No email inbox is connected in Janus to send from. Connect one under "
                'Inbox → Numbers and inboxes, or send with channel "manual".',
                409,
            )
        number_id = inbox.numberId
    out = await quotes_send.send(
        db,
        key.actor,
        quote_id,
        qs.SendIn(
            channel=data.channel,
            numberId=number_id,
            subject=data.subject,
            message=data.message,
            note=data.note,
        ),
        request_ip(request),
    )
    _audit(db, key, request, "api.quote_sent", out.quote.id)
    await _keep(db, row_id, 200, out)
    return out


@app.get(
    "/quotes/{quote_id}/pdf",
    tags=["Quotes"],
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}, "description": "The quote's PDF"}},
)
async def quote_pdf(
    quote_id: QuoteId,
    key: Annotated[Principal, Depends(scope("quotes:read"))],
    db: Db,
    version: Annotated[int | None, Query(ge=1, le=1000)] = None,
) -> Response:
    """The PDF, as the customer gets it (a sent version is the frozen copy). Refused with 403
    `field_hidden` when the key's maker may not see some of the quote's details."""
    if {"amount", "discount", "phone", "email", "gstin", "address"} & fs.current().hidden:
        raise ApiError(
            "field_hidden",
            "The role of this key's maker hides some of this quote's details, so it can't "
            "download the quote PDF.",
            403,
        )
    quote = await quotes.visible(db, key.actor, quote_id)
    data, name = await quotes_doc.pdf_of(db, quote, version)
    return _pdf(data, name, inline=False)
