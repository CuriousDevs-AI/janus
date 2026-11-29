"""Marketplace accounts in Business Management → Plugins, and their public intake address."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.plugins.marketplaces import schemas, service

router = APIRouter(prefix="/v1", tags=["Plugins"])
Manager = Annotated[Actor, Depends(require("sources:manage"))]


@router.post(
    "/plugins/marketplaces/connections", status_code=201, response_model=schemas.ConnectedOut
)
async def connect(
    data: schemas.ConnectInput, actor: Manager, db: Db, request: Request
) -> schemas.ConnectedOut:
    return await service.connect(db, actor, data, request_ip(request))


@router.get("/plugins/marketplaces/{connection_id}", response_model=schemas.MarketplaceOut)
async def details(connection_id: Identifier, actor: Manager, db: Db) -> schemas.MarketplaceOut:
    return await service.details(db, actor.session.tenant_id, connection_id)


@router.put(
    "/plugins/marketplaces/{connection_id}/credentials", response_model=schemas.MarketplaceOut
)
async def credentials(
    connection_id: Identifier,
    data: schemas.CredentialsInput,
    actor: Manager,
    db: Db,
    request: Request,
) -> schemas.MarketplaceOut:
    return await service.set_credentials(db, actor, connection_id, data, request_ip(request))


@router.post("/plugins/marketplaces/{connection_id}/fetch", response_model=schemas.MarketplaceOut)
async def fetch(
    connection_id: Identifier, data: schemas.FetchInput, actor: Manager, db: Db
) -> schemas.MarketplaceOut:
    return await service.fetch_now(db, actor, connection_id, data)


@router.api_route("/ingest/marketplaces/{public_key}/{token}", methods=["GET", "POST"])
async def intake(public_key: str, token: str, request: Request, db: Db) -> Response:
    """IndiaMART's Push API, JustDial's (and other portals') push, and forwarded enquiry
    emails. The token in the path is the account's secret."""
    return await service.receive(db, public_key, token, request)
