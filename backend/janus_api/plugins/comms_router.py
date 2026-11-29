"""Email inboxes (IMAP, Microsoft 365, Gmail) and telephony settings, under /v1/plugins."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.plugins import call_pulls, mail
from janus_api.whatsapp.schemas import ConnectionOut

router = APIRouter(prefix="/v1/plugins", tags=["Plugins"])
Manager = Annotated[Actor, Depends(require("sources:manage"))]
Provider = Annotated[str, Path(pattern="^(microsoft|gmail)$")]


@router.get("/email/ways", response_model=list[mail.EmailWay])
async def email_ways(actor: Manager) -> list[mail.EmailWay]:
    """Which ways of connecting an inbox this server offers, and why not when it does not."""
    return mail.ways()


@router.post("/email/imap", response_model=ConnectionOut, status_code=201)
async def connect_imap(
    data: mail.ImapMailboxInput, actor: Manager, db: Db, request: Request
) -> ConnectionOut:
    return await mail.connect_imap(db, actor, data, request_ip(request))


@router.get("/email/oauth/{provider}/start", response_model=mail.OAuthStartOut)
async def oauth_start(provider: Provider, actor: Manager) -> mail.OAuthStartOut:
    return mail.oauth_start(actor, provider)


@router.post("/email/oauth/{provider}/finish", response_model=ConnectionOut, status_code=201)
async def oauth_finish(
    provider: Provider, data: mail.OAuthFinishInput, actor: Manager, db: Db, request: Request
) -> ConnectionOut:
    return await mail.oauth_finish(db, actor, provider, data, request_ip(request))


@router.get("/connections/{connection_id}/mail", response_model=mail.MailStatusOut)
async def mail_status(connection_id: Identifier, actor: Manager, db: Db) -> mail.MailStatusOut:
    return await mail.status(db, actor.session.tenant_id, connection_id)


@router.get("/connections/{connection_id}/calls", response_model=call_pulls.CallSettingsOut)
async def call_settings(
    connection_id: Identifier, actor: Manager, db: Db
) -> call_pulls.CallSettingsOut:
    return await call_pulls.settings_out(db, actor.session.tenant_id, connection_id)


@router.patch("/connections/{connection_id}/calls", response_model=call_pulls.CallSettingsOut)
async def update_call_settings(
    connection_id: Identifier,
    data: call_pulls.CallSettingsInput,
    actor: Manager,
    db: Db,
    request: Request,
) -> call_pulls.CallSettingsOut:
    return await call_pulls.update_settings(db, actor, connection_id, data, request_ip(request))
