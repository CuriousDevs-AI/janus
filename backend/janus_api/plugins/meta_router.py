"""Meta in Plugins (connect, Pages and forms, backfill) and Janus's one Meta app webhook."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.plugins import meta_schemas as ms
from janus_api.plugins import meta_service
from janus_api.plugins.providers import meta_compliance, meta_webhook

router = APIRouter(prefix="/v1", tags=["Plugins: Meta"])
Manager = Annotated[Actor, Depends(require("sources:manage"))]
Reader = Annotated[Actor, Depends(require("leads:read_own"))]


@router.get("/plugins/meta/status", response_model=ms.MetaStatus)
async def status(actor: Reader) -> ms.MetaStatus:
    return meta_service.status()


@router.post("/plugins/meta/login", response_model=ms.LoginOut)
async def login(data: ms.LoginInput, actor: Manager, db: Db) -> ms.LoginOut:
    return await meta_service.login(db, actor, data)


@router.post("/plugins/meta/finish", response_model=ms.FinishOut)
async def finish(data: ms.FinishInput, actor: Manager, db: Db, request: Request) -> ms.FinishOut:
    return await meta_service.finish(db, actor, data, request_ip(request))


@router.get("/plugins/meta/connections/{connection_id}/pages", response_model=list[ms.PageOut])
async def pages(
    connection_id: Identifier,
    actor: Manager,
    db: Db,
    refresh: Annotated[bool, Query()] = False,
) -> list[ms.PageOut]:
    return await meta_service.list_pages(db, actor, connection_id, refresh)


@router.put("/plugins/meta/connections/{connection_id}/pages", response_model=ms.PagesOut)
async def save_pages(
    connection_id: Identifier, data: ms.PagesInput, actor: Manager, db: Db, request: Request
) -> ms.PagesOut:
    return await meta_service.save_pages(db, actor, connection_id, data, request_ip(request))


@router.post("/plugins/meta/connections/{connection_id}/backfill", response_model=ms.BackfillOut)
async def backfill(connection_id: Identifier, actor: Manager, db: Db) -> ms.BackfillOut:
    return await meta_service.run_backfill(db, actor, connection_id)


@router.get("/ingest/meta", response_class=PlainTextResponse)
async def verify(request: Request) -> str:
    """Meta's check of the app's callback URL (Pages, Instagram and WhatsApp share it)."""
    return meta_webhook.verify(request)


@router.post("/ingest/meta")
async def receive(db: Db, request: Request) -> dict[str, str]:
    await meta_webhook.receive(db, request)
    return {"status": "received"}


@router.post("/ingest/meta/deauthorize")
async def deauthorize(db: Db, request: Request) -> dict[str, str]:
    """Someone removed Janus from their Facebook account: their sign-ins are forgotten."""
    user = meta_compliance.person(await meta_webhook.read(request))
    await meta_compliance.forget(db, user, erase=False)
    return {"status": "received"}


@router.post("/ingest/meta/data-deletion")
async def data_deletion(db: Db, request: Request) -> dict[str, str]:
    """Someone asked for their Facebook data to be deleted; the answer is the shape Meta wants."""
    user = meta_compliance.person(await meta_webhook.read(request))
    await meta_compliance.forget(db, user, erase=True)
    code = meta_compliance.confirmation()
    return {"url": meta_compliance.status_url(code), "confirmation_code": code}


@router.get("/ingest/meta/data-deletion/{code}", response_class=HTMLResponse)
async def data_deletion_status(code: str) -> str:
    return meta_compliance.page(meta_compliance.confirmed_on(code))
