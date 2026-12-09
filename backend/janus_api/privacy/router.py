"""Business → Privacy & DPDP: /v1/privacy/… (settings:manage), and the public request form at
/v1/public/privacy/… (no account; the form's key or the emailed link names the company)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, Field

from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require, visitor_ip
from janus_api.core.errors import ApiError
from janus_api.privacy import consent, public, service

router = APIRouter(prefix="/v1/privacy", tags=["Privacy"])
public_router = APIRouter(prefix="/v1/public/privacy", tags=["Privacy"])
Admin = Annotated[Actor, Depends(require("settings:manage"))]
Id = Annotated[int, Path(ge=1, le=10**18)]


class ConfirmIn(BaseModel):
    confirm: str = Field(max_length=20)


class ConsentIn(BaseModel):
    purpose: str = Field(pattern=r"^(marketing_email|whatsapp|calls|sms)$")
    action: str = Field(pattern=r"^(granted|withdrawn)$")
    source: str = Field(
        default="manual",
        pattern=r"^(web_form|whatsapp|import|booking_page|manual|privacy_request)$",
    )
    note: str = Field(default="", max_length=300)


@router.get("/settings")
async def get_settings(actor: Admin, db: Db) -> dict[str, Any]:
    return service.settings_out(await service.settings_row(db, actor.session.tenant_id))


@router.put("/settings")
async def put_settings(
    data: service.SettingsIn, actor: Admin, db: Db, request: Request
) -> dict[str, Any]:
    return await service.update_settings(
        db, actor.session.tenant_id, actor.user.id, data, request_ip(request)
    )


@router.get("/summary")
async def summary(actor: Admin, db: Db) -> dict[str, int]:
    """Open and overdue requests, for the Business Overview card."""
    return await service.summary(db, actor.session.tenant_id)


@router.get("/requests")
async def list_requests(
    actor: Admin,
    db: Db,
    view: Annotated[str, Query(pattern=r"^(active|unverified|closed|all)$")] = "active",
) -> list[dict[str, Any]]:
    return await service.list_requests(db, actor.session.tenant_id, view)


@router.post("/requests", status_code=201)
async def create_request(
    data: service.RequestIn, actor: Admin, db: Db, request: Request
) -> dict[str, Any]:
    return await service.create_request(
        db, actor.session.tenant_id, actor.user, data, request_ip(request)
    )


@router.get("/requests/{request_id}")
async def get_request(request_id: Id, actor: Admin, db: Db) -> dict[str, Any]:
    return await service.request_detail(db, actor.session.tenant_id, request_id)


@router.patch("/requests/{request_id}")
async def update_request(
    request_id: Id, data: service.RequestPatch, actor: Admin, db: Db, request: Request
) -> dict[str, Any]:
    return await service.update_request(
        db, actor.session.tenant_id, actor.user, request_id, data, request_ip(request)
    )


@router.get("/requests/{request_id}/export")
async def export(request_id: Id, actor: Admin, db: Db, request: Request) -> dict[str, Any]:
    """Everything held about the person, to download and send them (access request)."""
    return await service.export_request(
        db, actor.session.tenant_id, actor.user, request_id, request_ip(request)
    )


@router.get("/requests/{request_id}/erasure-preview")
async def erasure_preview(request_id: Id, actor: Admin, db: Db) -> dict[str, Any]:
    """What erasing the person would change and keep. Changes nothing."""
    return await service.erasure_preview(db, actor.session.tenant_id, request_id)


@router.post("/requests/{request_id}/erase")
async def erase(
    request_id: Id, data: ConfirmIn, actor: Admin, db: Db, request: Request
) -> dict[str, Any]:
    return await service.erase(
        db, actor.session.tenant_id, actor.user, request_id, data.confirm, request_ip(request)
    )


@router.get("/members")
async def members(actor: Admin, db: Db) -> list[dict[str, str]]:
    """Who a request can be assigned to: the company's active members."""
    from janus_api.org.service import active_people

    people = await active_people(db, actor.session.tenant_id)
    return [{"id": str(user_id), "name": name} for user_id, name, _email in people]


@router.get("/people")
async def people(
    actor: Admin, db: Db, q: Annotated[str, Query(max_length=100)] = ""
) -> list[dict[str, Any]]:
    """Customers to link a request to, by name, email or phone."""
    return await service.search_people(db, actor.session.tenant_id, q)


@router.get("/people/{contact_id}/consent")
async def consent_history(contact_id: Id, actor: Admin, db: Db) -> dict[str, Any]:
    tenant_id = actor.session.tenant_id
    contact = await service._contact(db, tenant_id, contact_id)
    return {
        "person": service._person(contact),
        "state": await consent.state(db, tenant_id, contact_id),
        "history": await consent.history(db, tenant_id, contact_id),
        "purposes": consent.PURPOSES,
    }


@router.post("/people/{contact_id}/consent", status_code=201)
async def record_consent(
    contact_id: Id, data: ConsentIn, actor: Admin, db: Db, request: Request
) -> dict[str, Any]:
    from janus_api.audit.service import record

    tenant_id = actor.session.tenant_id
    contact = await service._contact(db, tenant_id, contact_id)
    if contact.erased_at is not None:
        raise ApiError("erased", "This person's details were erased.", 409)
    await consent.record_consent(
        db,
        contact,
        data.purpose,
        data.action,
        data.source,
        user_id=actor.user.id,
        note=data.note.strip(),
    )
    record(
        db,
        "privacy.consent_recorded",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"contact_id": contact_id, "purpose": data.purpose, "action": data.action},
    )
    return await consent_history(contact_id, actor, db)


# ── Public ───────────────────────────────────────────────────────────────────────────────────


@public_router.get("/{key}")
async def public_form(key: Annotated[str, Path(max_length=40)], db: Db) -> dict[str, Any]:
    return await public.form_info(db, key)


@public_router.post("/verify/{token}")
async def public_verify(token: Annotated[str, Path(max_length=80)], db: Db) -> dict[str, Any]:
    return await public.verify(db, token)


@public_router.post("/{key}", status_code=202)
async def public_submit(
    key: Annotated[str, Path(max_length=40)],
    data: public.PublicRequestIn,
    db: Db,
    request: Request,
) -> dict[str, Any]:
    return await public.submit(db, key, data, visitor_ip(request))
