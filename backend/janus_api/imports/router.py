"""Business Management → Plugins → Bring your data: the guided importer and CRM migrations.

Everything here needs sources:manage with a verified email (owners and admins), as connecting
plugins does. The OAuth callback is the one public route: the provider's redirect carries the
state Janus made, which is what proves who started the sign-in.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse, Response

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.imports import reader, schemas, service

router = APIRouter(prefix="/v1/imports", tags=["Imports"])
Manager = Annotated[Actor, Depends(require("sources:manage"))]
Limit = Annotated[int, Query(ge=1, le=200)]
Provider = Annotated[str, Query(pattern="^(zoho_crm|hubspot)$")]


@router.get("/catalog", response_model=schemas.CatalogOut)
async def catalog(actor: Manager) -> schemas.CatalogOut:
    return service.catalog()


@router.get("", response_model=list[schemas.ImportOut])
async def imports(
    actor: Manager,
    db: Db,
    system: Annotated[str | None, Query(pattern="^[a-z0-9_]{2,30}$")] = None,
    limit: Limit = 50,
) -> list[schemas.ImportOut]:
    return await service.list_imports(db, actor.session.tenant_id, system, limit)


@router.post("", status_code=201, response_model=schemas.ImportOut)
async def upload(
    request: Request,
    actor: Manager,
    db: Db,
    system: Annotated[str, Query(pattern="^[a-z0-9_]{2,30}$")] = "generic",
    object: Annotated[
        str, Query(pattern="^(companies|customers|leads|deals|activities)$")
    ] = "leads",
    crmId: Annotated[int | None, Query(ge=1)] = None,
    fileName: Annotated[str, Query(max_length=255)] = "import.csv",
) -> schemas.ImportOut:
    """The file is the request body (up to 50 MB), so it is read as it streams in."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > reader.MAX_BYTES:
            raise ApiError("payload_too_large", "Upload a file of up to 50 MB.", 413)
        body.extend(chunk)
    return await service.upload(
        db,
        actor,
        system,
        object,
        crmId,
        fileName,
        request.headers.get("content-type", ""),
        bytes(body),
        request_ip(request),
    )


@router.get("/connections", response_model=list[schemas.ImportConnectionOut])
async def connections(
    actor: Manager, db: Db, plugin: Annotated[str | None, Query(max_length=40)] = None
) -> list[schemas.ImportConnectionOut]:
    return await service.connections(db, actor.session.tenant_id, plugin)


@router.post(
    "/connections/leadsquared", status_code=201, response_model=schemas.ImportConnectionOut
)
async def connect_leadsquared(
    data: schemas.LeadSquaredConnect, actor: Manager, db: Db, request: Request
) -> schemas.ImportConnectionOut:
    return await service.connect_leadsquared(db, actor, data, request_ip(request))


@router.post(
    "/connections/{connection_id}/fetch", status_code=201, response_model=schemas.ImportOut
)
async def fetch(
    connection_id: Identifier, data: schemas.FetchInput, actor: Manager, db: Db, request: Request
) -> schemas.ImportOut:
    return await service.fetch(db, actor, connection_id, data, request_ip(request))


@router.post("/connections/{connection_id}/disconnect", status_code=204)
async def disconnect(connection_id: Identifier, actor: Manager, db: Db, request: Request) -> None:
    await service.disconnect(db, actor, connection_id, request_ip(request))


@router.post("/oauth/{provider}/start", response_model=schemas.OAuthUrl)
async def oauth_start(
    provider: str, data: schemas.OAuthStart, actor: Manager, db: Db
) -> schemas.OAuthUrl:
    return await service.oauth_start(db, actor, provider, data)


@router.get("/oauth/{provider}/callback", include_in_schema=False)
async def oauth_callback(
    provider: str,
    db: Db,
    code: Annotated[str | None, Query(max_length=2000)] = None,
    state: Annotated[str | None, Query(max_length=200)] = None,
    error: Annotated[str | None, Query(max_length=200)] = None,
    location: Annotated[str | None, Query(max_length=10)] = None,
    accounts_server: Annotated[str | None, Query(alias="accounts-server", max_length=100)] = None,
) -> RedirectResponse:
    target = await service.oauth_callback(
        db, provider, code, state, error, location, accounts_server
    )
    return RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})


@router.get("/{import_id}", response_model=schemas.ImportDetail)
async def detail(import_id: Identifier, actor: Manager, db: Db) -> schemas.ImportDetail:
    return await service.detail(db, actor.session.tenant_id, import_id)


@router.put("/{import_id}", response_model=schemas.ImportDetail)
async def save(
    import_id: Identifier, data: schemas.ImportSettings, actor: Manager, db: Db
) -> schemas.ImportDetail:
    return await service.save_settings(db, actor, import_id, data)


@router.post("/{import_id}/start", response_model=schemas.ImportOut)
async def start(
    import_id: Identifier, actor: Manager, db: Db, request: Request
) -> schemas.ImportOut:
    return await service.start(db, actor, import_id, request_ip(request))


@router.post("/{import_id}/cancel", response_model=schemas.ImportOut)
async def cancel(import_id: Identifier, actor: Manager, db: Db) -> schemas.ImportOut:
    return await service.cancel(db, actor, import_id)


@router.post("/{import_id}/undo", response_model=schemas.ImportOut)
async def undo(
    import_id: Identifier, actor: Manager, db: Db, request: Request
) -> schemas.ImportOut:
    return await service.undo(db, actor, import_id, request_ip(request))


@router.get("/{import_id}/issues", response_model=list[schemas.IssueOut])
async def issues(
    import_id: Identifier,
    actor: Manager,
    db: Db,
    severity: Annotated[str | None, Query(pattern="^(error|warning|skipped)$")] = None,
    after_id: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Limit = 100,
) -> list[schemas.IssueOut]:
    return await service.issues(db, actor.session.tenant_id, import_id, severity, after_id, limit)


@router.get("/{import_id}/errors")
async def errors(import_id: Identifier, actor: Manager, db: Db) -> Response:
    name, data = await service.error_report(db, actor.session.tenant_id, import_id)
    return Response(
        data,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "private, no-store",
        },
    )
