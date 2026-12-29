"""Business → Developers: the company's API keys and outbound webhooks (/v1/developers).

Admins only (settings:manage), the same permission the menu item asks for. Every change is in
the audit log.
"""

import secrets
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func, select

from janus_api.audit.service import record
from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.business import webhooks
from janus_api.core.config import get_settings
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.developers import keys, outbound
from janus_api.developers.models import WebhookDelivery, WebhookEndpoint
from janus_api.org.service import lock_workspace

router = APIRouter(prefix="/v1/developers", tags=["Developers"])
Admin = Annotated[Actor, Depends(require("settings:manage"))]
MAX_ENDPOINTS = 20
SCOPE_LABELS = {
    "leads:read": "Read leads",
    "leads:write": "Add and change leads",
    "deals:read": "Read deals",
    "deals:write": "Add and change deals",
    "customers:read": "Read customers",
    "customers:write": "Add and change customers",
    "tasks:read": "Read tasks and activities",
    "tasks:write": "Add, change and complete tasks",
    "quotes:read": "Read quotes and their PDFs",
    "quotes:write": "Draft, change and send quotes",
}
Event = Literal[
    "lead.created",
    "lead.updated",
    "lead.stage_changed",
    "deal.stage_changed",
    "deal.won",
    "deal.lost",
    "customer.created",
    "quote.accepted",
    "task.completed",
]


def base_url() -> str:
    return str(get_settings().public_api_url).rstrip("/") + "/public/v1"


class Choice(BaseModel):
    id: str
    label: str


class Overview(BaseModel):
    baseUrl: str
    docsUrl: str
    openapiUrl: str
    scopes: list[Choice]
    events: list[Choice]
    ratePerMinute: int
    https: bool


@router.get("/overview", response_model=Overview)
async def overview(actor: Admin) -> Overview:
    """What the API docs page needs: this server's public base URL, scopes and events."""
    base = base_url()
    return Overview(
        baseUrl=base,
        docsUrl=base + "/docs",
        openapiUrl=base + "/openapi.json",
        scopes=[
            Choice(id=k, label=SCOPE_LABELS[k]) for k in keys.allowed_scopes(actor.permissions)
        ],
        events=[Choice(id=k, label=v) for k, v in outbound.EVENTS.items()],
        ratePerMinute=get_settings().developer_api_per_minute,
        https=base.startswith("https://"),
    )


# --- Keys -----------------------------------------------------------------------------------------


@router.get("/keys", response_model=list[keys.KeyOut])
async def list_keys(actor: Admin, db: Db) -> list[keys.KeyOut]:
    return await keys.list_keys(db, actor.session.tenant_id)


@router.post("/keys", response_model=keys.KeySecret, status_code=201)
async def create_key(
    data: keys.KeyCreate, actor: Admin, db: Db, request: Request
) -> keys.KeySecret:
    """A new key. Its secret is in this answer only; Janus keeps just a hash."""
    return await keys.create_key(db, actor, data, request_ip(request))


@router.post("/keys/{key_id}/revoke", response_model=keys.KeyOut)
async def revoke_key(key_id: Identifier, actor: Admin, db: Db, request: Request) -> keys.KeyOut:
    return await keys.revoke_key(db, actor, key_id, request_ip(request))


# --- Webhooks -------------------------------------------------------------------------------------


class EndpointIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=webhooks.MAX_URL)
    description: str = Field(default="", max_length=200)
    events: list[Event] = Field(min_length=1, max_length=len(outbound.EVENTS))

    @field_validator("url")
    @classmethod
    def callable_url(cls, value: str) -> str:
        value = value.strip()
        problem = webhooks.url_problem(value)
        if problem:
            raise ValueError("Janus cannot call this address: " + problem)
        return value


class EndpointPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str | None = Field(default=None, min_length=8, max_length=webhooks.MAX_URL)
    description: str | None = Field(default=None, max_length=200)
    events: list[Event] | None = Field(default=None, min_length=1)
    enabled: bool | None = None

    @field_validator("url")
    @classmethod
    def callable_url(cls, value: str | None) -> str | None:
        return None if value is None else EndpointIn.callable_url(value)


class LastDelivery(BaseModel):
    at: datetime
    event: str
    status: str
    responseCode: int | None


class EndpointOut(BaseModel):
    id: str
    url: str
    description: str
    events: list[str]
    status: Literal["active", "disabled"]
    failureStreak: int
    disabledReason: str | None
    disabledAt: datetime | None
    createdAt: datetime
    last: LastDelivery | None = None
    waiting: int = 0


class EndpointSecret(EndpointOut):
    secret: str


class DeliveryOut(BaseModel):
    id: str
    eventId: str
    event: str
    test: bool
    status: Literal["pending", "delivered", "failed"]
    attempts: int
    responseCode: int | None
    error: str | None
    createdAt: datetime
    lastAttemptAt: datetime | None
    nextAttemptAt: datetime | None
    deliveredAt: datetime | None
    payload: dict[str, Any]


class DeliveryPage(BaseModel):
    items: list[DeliveryOut]
    nextBefore: str | None


def _secret() -> str:
    return "whsec_" + secrets.token_hex(24)


def endpoint_out(e: WebhookEndpoint, last: WebhookDelivery | None = None, waiting: int = 0) -> Any:
    return EndpointOut(
        id=str(e.id),
        url=e.url,
        description=e.description,
        events=[ev for ev in outbound.EVENTS if ev in e.events],
        status="disabled" if e.status == "disabled" else "active",
        failureStreak=e.failure_streak,
        disabledReason=e.disabled_reason,
        disabledAt=e.disabled_at,
        createdAt=e.created_at,
        last=LastDelivery(
            at=last.last_attempt_at or last.created_at,
            event=last.event,
            status=last.status,
            responseCode=last.response_code,
        )
        if last
        else None,
        waiting=waiting,
    )


def delivery_out(d: WebhookDelivery) -> DeliveryOut:
    return DeliveryOut(
        id=str(d.id),
        eventId=d.event_id,
        event=d.event,
        test=d.is_test,
        status=d.status,
        attempts=d.attempts,
        responseCode=d.response_code,
        error=d.last_error,
        createdAt=d.created_at,
        lastAttemptAt=d.last_attempt_at,
        nextAttemptAt=d.next_attempt_at if d.status == "pending" else None,
        deliveredAt=d.delivered_at,
        payload=d.payload,
    )


async def _endpoint(db: Db, tenant_id: int, endpoint_id: int, lock: bool = False) -> Any:
    query = select(WebhookEndpoint).where(
        WebhookEndpoint.tenant_id == tenant_id,
        WebhookEndpoint.id == endpoint_id,
        WebhookEndpoint.kind == "webhook",  # Slack and Teams alerts are managed in Plugins.
    )
    if lock:
        query = query.with_for_update()
    endpoint = await db.scalar(query)
    if endpoint is None:
        raise ApiError("not_found", "Webhook not found.", 404)
    return endpoint


@router.get("/webhooks", response_model=list[EndpointOut])
async def list_endpoints(actor: Admin, db: Db) -> list[Any]:
    tenant_id = actor.session.tenant_id
    endpoints = (
        await db.scalars(
            select(WebhookEndpoint)
            .where(WebhookEndpoint.tenant_id == tenant_id, WebhookEndpoint.kind == "webhook")
            .order_by(WebhookEndpoint.id)
        )
    ).all()
    ids = [e.id for e in endpoints]
    latest = (
        await db.scalars(
            select(WebhookDelivery)
            .distinct(WebhookDelivery.endpoint_id)
            .where(WebhookDelivery.tenant_id == tenant_id, WebhookDelivery.endpoint_id.in_(ids))
            .order_by(WebhookDelivery.endpoint_id, WebhookDelivery.id.desc())
        )
    ).all()
    waiting: dict[int, int] = dict(
        (
            await db.execute(
                select(WebhookDelivery.endpoint_id, func.count())
                .where(
                    WebhookDelivery.tenant_id == tenant_id,
                    WebhookDelivery.endpoint_id.in_(ids),
                    WebhookDelivery.status == "pending",
                )
                .group_by(WebhookDelivery.endpoint_id)
            )
        )
        .tuples()
        .all()
    )
    last = {d.endpoint_id: d for d in latest}
    return [endpoint_out(e, last.get(e.id), int(waiting.get(e.id, 0))) for e in endpoints]


@router.post("/webhooks", response_model=EndpointSecret, status_code=201)
async def create_endpoint(data: EndpointIn, actor: Admin, db: Db, request: Request) -> Any:
    """A new endpoint. Its signing secret is in this answer only (make a new one to see one)."""
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "settings:manage")
    count = await db.scalar(
        select(func.count(WebhookEndpoint.id)).where(
            WebhookEndpoint.tenant_id == tenant_id, WebhookEndpoint.kind == "webhook"
        )
    )
    if int(count or 0) >= MAX_ENDPOINTS:
        raise ApiError("too_many_webhooks", f"A company may have {MAX_ENDPOINTS} webhooks.", 422)
    secret = _secret()
    endpoint = WebhookEndpoint(
        tenant_id=tenant_id,
        url=data.url,
        description=data.description.strip(),
        events=sorted(set(data.events), key=list(outbound.EVENTS).index),
        secret_encrypted=cipher().encrypt(secret.encode()).decode(),
        created_by=actor.user.id,
    )
    db.add(endpoint)
    await db.flush()
    await db.refresh(endpoint)
    record(
        db,
        "webhook.created",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={
            "endpoint_id": endpoint.id,
            "url": endpoint.url[:200],
            "events": ", ".join(endpoint.events),
        },
    )
    return EndpointSecret(**endpoint_out(endpoint).model_dump(), secret=secret)


@router.patch("/webhooks/{endpoint_id}", response_model=EndpointOut)
async def update_endpoint(
    endpoint_id: Identifier, data: EndpointPatch, actor: Admin, db: Db, request: Request
) -> Any:
    tenant_id = actor.session.tenant_id
    endpoint = await _endpoint(db, tenant_id, endpoint_id, lock=True)
    changed: dict[str, str | int | bool] = {"endpoint_id": endpoint.id}
    if data.url is not None and data.url != endpoint.url:
        endpoint.url = data.url
        changed["url"] = data.url[:200]
    if data.description is not None:
        endpoint.description = data.description.strip()
    if data.events is not None:
        endpoint.events = sorted(set(data.events), key=list(outbound.EVENTS).index)
        changed["events"] = ", ".join(endpoint.events)
    if data.enabled is not None:
        if data.enabled and endpoint.status != "active":
            endpoint.status = "active"
            endpoint.failure_streak = 0
            endpoint.disabled_reason = endpoint.disabled_at = None
            changed["enabled"] = True
        elif not data.enabled and endpoint.status == "active":
            endpoint.status = "disabled"
            endpoint.disabled_at = now()
            endpoint.disabled_reason = f"Switched off by {actor.user.name}."
            changed["enabled"] = False
    record(
        db,
        "webhook.updated",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details=changed,
    )
    await db.flush()
    return endpoint_out(endpoint)


@router.delete("/webhooks/{endpoint_id}", status_code=204)
async def delete_endpoint(
    endpoint_id: Identifier, actor: Admin, db: Db, request: Request
) -> Response:
    tenant_id = actor.session.tenant_id
    endpoint = await _endpoint(db, tenant_id, endpoint_id, lock=True)
    await db.execute(
        delete(WebhookDelivery).where(
            WebhookDelivery.tenant_id == tenant_id, WebhookDelivery.endpoint_id == endpoint.id
        )
    )
    await db.delete(endpoint)
    record(
        db,
        "webhook.deleted",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"endpoint_id": endpoint_id, "url": endpoint.url[:200]},
    )
    return Response(status_code=204)


@router.post("/webhooks/{endpoint_id}/rotate-secret", response_model=EndpointSecret)
async def rotate_secret(endpoint_id: Identifier, actor: Admin, db: Db, request: Request) -> Any:
    """A new signing secret; the old one stops working at once."""
    tenant_id = actor.session.tenant_id
    endpoint = await _endpoint(db, tenant_id, endpoint_id, lock=True)
    secret = _secret()
    endpoint.secret_encrypted = cipher().encrypt(secret.encode()).decode()
    record(
        db,
        "webhook.secret_rotated",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"endpoint_id": endpoint.id},
    )
    return EndpointSecret(**endpoint_out(endpoint).model_dump(), secret=secret)


@router.post("/webhooks/{endpoint_id}/test", response_model=DeliveryOut)
async def send_test(endpoint_id: Identifier, actor: Admin, db: Db, request: Request) -> Any:
    """Sends a signed `ping` now and answers with what the receiver said. Not retried, and it
    does not count towards switching the endpoint off."""
    tenant_id = actor.session.tenant_id
    endpoint = await _endpoint(db, tenant_id, endpoint_id)
    payload = outbound.envelope(
        "ping",
        {"message": "A test from Janus. Check the signature, then answer with any 2xx code."},
        test=True,
    )
    delivery = WebhookDelivery(
        tenant_id=tenant_id,
        endpoint_id=endpoint.id,
        event="ping",
        event_id=payload["id"],
        payload=payload,
        is_test=True,
        status="pending",
        attempts=0,
    )
    db.add(delivery)
    delivered, _retry = await outbound.send(endpoint, delivery)
    if not delivered:
        delivery.status = "failed"
    await db.flush()
    await db.refresh(delivery)
    record(
        db,
        "webhook.tested",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"endpoint_id": endpoint.id, "delivered": delivered},
    )
    return delivery_out(delivery)


@router.get("/webhooks/{endpoint_id}/deliveries", response_model=DeliveryPage)
async def deliveries(
    endpoint_id: Identifier,
    actor: Admin,
    db: Db,
    before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> DeliveryPage:
    tenant_id = actor.session.tenant_id
    await _endpoint(db, tenant_id, endpoint_id)
    query = select(WebhookDelivery).where(
        WebhookDelivery.tenant_id == tenant_id, WebhookDelivery.endpoint_id == endpoint_id
    )
    if before:
        query = query.where(WebhookDelivery.id < before)
    rows = (await db.scalars(query.order_by(WebhookDelivery.id.desc()).limit(limit + 1))).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return DeliveryPage(
        items=[delivery_out(d) for d in rows],
        nextBefore=str(rows[-1].id) if more and rows else None,
    )


@router.post("/webhooks/{endpoint_id}/deliveries/{delivery_id}/retry", response_model=DeliveryOut)
async def retry_delivery(
    endpoint_id: Identifier, delivery_id: Identifier, actor: Admin, db: Db, request: Request
) -> Any:
    """Sends a failed delivery again, from the start of its retries."""
    tenant_id = actor.session.tenant_id
    endpoint = await _endpoint(db, tenant_id, endpoint_id)
    if endpoint.status != "active":
        raise ApiError("webhook_off", "Switch the webhook on before sending again.", 409)
    delivery = await db.scalar(
        select(WebhookDelivery)
        .where(
            WebhookDelivery.tenant_id == tenant_id,
            WebhookDelivery.endpoint_id == endpoint_id,
            WebhookDelivery.id == delivery_id,
        )
        .with_for_update()
    )
    if delivery is None:
        raise ApiError("not_found", "Delivery not found.", 404)
    if delivery.is_test or delivery.status != "failed":
        raise ApiError("not_failed", "Only a failed event can be sent again.", 409)
    delivery.status, delivery.attempts, delivery.next_attempt_at = "pending", 0, now()
    record(
        db,
        "webhook.redelivered",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"endpoint_id": endpoint.id, "delivery_id": delivery.id},
    )
    await db.flush()
    return delivery_out(delivery)
