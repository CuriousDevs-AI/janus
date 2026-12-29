"""Business Management → Plugins (connections) and each workspace's switches (routes)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.plugins import alerts, schemas, service

router = APIRouter(prefix="/v1/plugins", tags=["Plugins"])
# Connecting accounts and switching them on for a CRM: owners and admins, verified email.
Manager = Annotated[Actor, Depends(require("sources:manage"))]
# Anyone in CRM & Sales may see what Janus connects to (so "ask an admin" can name it).
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Limit = Annotated[int, Query(ge=1, le=200)]


@router.get("/catalog", response_model=list[schemas.CategoryOut])
async def catalog(actor: Reader, db: Db) -> list[schemas.CategoryOut]:
    return await service.catalog(db, actor.session.tenant_id)


@router.get("/connections", response_model=list[schemas.ConnectionOut])
async def connections(
    actor: Manager, db: Db, plugin: Annotated[str | None, Query(max_length=40)] = None
) -> list[schemas.ConnectionOut]:
    return await service.list_connections(db, actor, plugin)


@router.post("/connections", status_code=201, response_model=schemas.ConnectionSecretOut)
async def connect(
    data: schemas.ConnectInput, actor: Manager, db: Db, request: Request
) -> schemas.ConnectionSecretOut:
    return await service.connect(db, actor, data, request_ip(request))


@router.post("/alerts", status_code=201, response_model=schemas.ConnectionOut)
async def connect_alerts(
    data: schemas.AlertConnectInput, actor: Manager, db: Db, request: Request
) -> schemas.ConnectionOut:
    """Slack or Microsoft Teams: posts a hello first, and saves nothing unless it is taken."""
    return await alerts.connect(db, actor, data, request_ip(request))


@router.get("/connections/{connection_id}/alerts", response_model=schemas.AlertSettingsOut)
async def alert_settings(
    connection_id: Identifier, actor: Manager, db: Db
) -> schemas.AlertSettingsOut:
    return await alerts.settings(db, actor, connection_id)


@router.put("/connections/{connection_id}/alerts", response_model=schemas.AlertSettingsOut)
async def change_alerts(
    connection_id: Identifier,
    data: schemas.AlertChangeInput,
    actor: Manager,
    db: Db,
    request: Request,
) -> schemas.AlertSettingsOut:
    return await alerts.change(db, actor, connection_id, data, request_ip(request))


@router.put("/connections/{connection_id}/signing-key", response_model=schemas.ConnectionOut)
async def save_signing_key(
    connection_id: Identifier,
    data: schemas.SigningKeyInput,
    actor: Manager,
    db: Db,
    request: Request,
) -> schemas.ConnectionOut:
    return await service.save_signing_key(db, actor, connection_id, data, request_ip(request))


@router.get("/connections/{connection_id}", response_model=schemas.ConnectionOut)
async def connection(connection_id: Identifier, actor: Manager, db: Db) -> schemas.ConnectionOut:
    return await service.connection_out(db, actor, connection_id)


@router.patch("/connections/{connection_id}", response_model=schemas.ConnectionOut)
async def rename(
    connection_id: Identifier, data: schemas.RenameInput, actor: Manager, db: Db
) -> schemas.ConnectionOut:
    return await service.rename(db, actor, connection_id, data)


@router.post("/connections/{connection_id}/disconnect", status_code=204)
async def disconnect(connection_id: Identifier, actor: Manager, db: Db, request: Request) -> None:
    await service.disconnect(db, actor, connection_id, request_ip(request))


@router.post("/connections/{connection_id}/reconnect", response_model=schemas.ConnectionOut)
async def reconnect(
    connection_id: Identifier, actor: Manager, db: Db, request: Request
) -> schemas.ConnectionOut:
    return await service.reconnect(db, actor, connection_id, request_ip(request))


@router.post(
    "/connections/{connection_id}/rotate-secret", response_model=schemas.ConnectionSecretOut
)
async def rotate_secret(
    connection_id: Identifier, actor: Manager, db: Db, request: Request
) -> schemas.ConnectionSecretOut:
    return await service.rotate_secret(db, actor, connection_id, request_ip(request))


@router.post("/connections/{connection_id}/test", response_model=schemas.TestOut)
async def test(
    connection_id: Identifier,
    data: schemas.TestInput,
    actor: Manager,
    db: Db,
    request: Request,
) -> schemas.TestOut:
    return await service.test(db, actor, connection_id, data, request_ip(request))


@router.get("/connections/{connection_id}/events", response_model=list[schemas.SyncEventOut])
async def events(
    connection_id: Identifier,
    actor: Manager,
    db: Db,
    before_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Limit = 50,
) -> list[schemas.SyncEventOut]:
    return await service.events(db, actor, connection_id, before_id, limit)


@router.post(
    "/connections/{connection_id}/events/{event_id}/retry", response_model=schemas.SyncEventOut
)
async def retry(
    connection_id: Identifier, event_id: Identifier, actor: Manager, db: Db
) -> schemas.SyncEventOut:
    return await service.retry(db, actor, connection_id, event_id)


@router.get("/routes", response_model=list[schemas.RouteOut])
async def routes(
    actor: Manager,
    db: Db,
    workspace: Annotated[str, Query(pattern="^crm_sales$")] = "crm_sales",
    crm_id: Annotated[int | None, Query(ge=1)] = None,
) -> list[schemas.RouteOut]:
    return await service.list_routes(db, actor, workspace, crm_id)


@router.get("/routes/summary", response_model=list[schemas.RouteSummaryOut])
async def route_summaries(actor: Reader, db: Db) -> list[schemas.RouteSummaryOut]:
    """What is switched on in each CRM the person may use, for everyone in CRM & Sales (read
    only)."""
    return await service.route_summaries(db, actor)


@router.post("/routes", status_code=201, response_model=schemas.RouteOut)
async def create_route(data: schemas.RouteCreate, actor: Manager, db: Db) -> schemas.RouteOut:
    return await service.create_route(db, actor, data)


@router.patch("/routes/{route_id}", response_model=schemas.RouteOut)
async def update_route(
    route_id: Identifier, data: schemas.RouteUpdate, actor: Manager, db: Db
) -> schemas.RouteOut:
    return await service.update_route(db, actor, route_id, data)


@router.delete("/routes/{route_id}", status_code=204)
async def delete_route(route_id: Identifier, actor: Manager, db: Db) -> None:
    await service.delete_route(db, actor, route_id)
