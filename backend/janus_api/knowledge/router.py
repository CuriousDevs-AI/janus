"""Knowledge API. Each source belongs to a workspace or the whole company (knowledge/areas.py):
people read and search the knowledge of the workspaces they can open; adding, changing and
removing needs knowledge:manage or the permission that runs that workspace."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import CurrentActor, Db, request_ip, require
from janus_api.crm import overview as crm
from janus_api.knowledge import areas, schemas, service
from janus_api.knowledge.service import Who
from janus_api.whatsapp import assist
from janus_api.whatsapp import service as chats

router = APIRouter(prefix="/v1/knowledge", tags=["Knowledge"])
# Reading is open to every member; what they see follows the workspaces they can open.
Reader = CurrentActor
Manager = Annotated[Actor, Depends(require("knowledge:manage"))]
Sender = Annotated[Actor, Depends(require("leads:write"))]


async def _hidden(db: Db, actor: Actor) -> frozenset[str]:
    """The CRM fields this person's role hides; typed facts follow them (`fact_as_read`)."""
    return await crm.hidden_for(db, actor.session.tenant_id, actor.user.id)


async def _one(db: Db, actor: Actor, source_id: int) -> schemas.SourceOut:
    found = await service.detail(db, source_id, actor.permissions, await _hidden(db, actor))
    return schemas.SourceOut.model_validate(found.model_dump())


async def _managed(db: Db, actor: Actor, source_id: int) -> None:
    """The source exists, and the person manages its workspace."""
    area = await service.area_of(db, source_id)
    if not areas.may_read(area, actor.permissions):
        await service.detail(db, source_id, actor.permissions, frozenset())  # not found
    areas.require_manage(area, actor.permissions)


@router.get("/sources", response_model=schemas.SourcesOut)
async def sources(actor: Reader, db: Db, area: schemas.Area | None = None) -> schemas.SourcesOut:
    """One workspace's knowledge with the company-wide (?area=hr-people), or all one can read."""
    return await service.list_sources(db, actor.permissions, await _hidden(db, actor), area)


@router.get("/sources/{source_id}", response_model=schemas.SourceDetail)
async def source(source_id: Identifier, actor: Reader, db: Db) -> schemas.SourceDetail:
    return await service.detail(db, source_id, actor.permissions, await _hidden(db, actor))


@router.post("/sources/text", response_model=schemas.SourceOut, status_code=201)
async def add_text(
    data: schemas.TextIn, actor: Reader, db: Db, request: Request
) -> schemas.SourceOut:
    areas.require_manage(data.area, actor.permissions)
    row = await service.add_text(db, Who.of(actor), data, request_ip(request))
    return await _one(db, actor, row.id)


@router.post("/sources/fact", response_model=schemas.SourceOut, status_code=201)
async def add_fact(
    data: schemas.FactIn, actor: Reader, db: Db, request: Request
) -> schemas.SourceOut:
    areas.require_manage(data.area, actor.permissions)
    row = await service.add_fact(db, Who.of(actor), data, request_ip(request))
    return await _one(db, actor, row.id)


@router.post("/sources/url", response_model=schemas.SourceOut, status_code=201)
async def add_url(
    data: schemas.UrlIn, actor: Reader, db: Db, request: Request
) -> schemas.SourceOut:
    areas.require_manage(data.area, actor.permissions)
    row = await service.add_url(db, Who.of(actor), data, request_ip(request))
    return await _one(db, actor, row.id)


@router.post("/sources/file", response_model=schemas.SourceOut, status_code=201)
async def add_file(
    file: Annotated[UploadFile, File()],
    actor: Reader,
    db: Db,
    request: Request,
    name: Annotated[str, Form(max_length=200)] = "",
    internal: Annotated[bool, Form()] = False,
    area: Annotated[schemas.Area, Form()] = "company",
) -> schemas.SourceOut:
    areas.require_manage(area, actor.permissions)
    data = await file.read(service.MAX_FILE_BYTES + 1)
    row = await service.add_file(
        db,
        Who.of(actor),
        file.filename or "file",
        data,
        name,
        internal,
        request_ip(request),
        area=area,
    )
    return await _one(db, actor, row.id)


@router.put("/sources/{source_id}/file", response_model=schemas.SourceOut)
async def replace_file(
    source_id: Identifier,
    file: Annotated[UploadFile, File()],
    actor: Reader,
    db: Db,
    request: Request,
) -> schemas.SourceOut:
    await _managed(db, actor, source_id)
    data = await file.read(service.MAX_FILE_BYTES + 1)
    row = await service.replace_file(
        db, Who.of(actor), source_id, file.filename or "file", data, request_ip(request)
    )
    return await _one(db, actor, row.id)


@router.patch("/sources/{source_id}", response_model=schemas.SourceOut)
async def change(
    source_id: Identifier, data: schemas.SourcePatch, actor: Reader, db: Db, request: Request
) -> schemas.SourceOut:
    await _managed(db, actor, source_id)
    if data.area is not None:
        areas.require_manage(data.area, actor.permissions)
    row = await service.patch(
        db, Who.of(actor), source_id, data, request_ip(request), await _hidden(db, actor)
    )
    return await _one(db, actor, row.id)


@router.post("/sources/{source_id}/reindex", response_model=schemas.SourceOut)
async def reindex(
    source_id: Identifier, actor: Reader, db: Db, request: Request
) -> schemas.SourceOut:
    await _managed(db, actor, source_id)
    row = await service.reindex(db, Who.of(actor), source_id, request_ip(request))
    return await _one(db, actor, row.id)


@router.post("/sources/{source_id}/approve", response_model=schemas.SourceOut)
async def approve(
    source_id: Identifier, actor: Reader, db: Db, request: Request
) -> schemas.SourceOut:
    await _managed(db, actor, source_id)
    row = await service.approve(db, Who.of(actor), source_id, request_ip(request))
    return await _one(db, actor, row.id)


@router.delete("/sources/{source_id}", status_code=204)
async def remove(source_id: Identifier, actor: Reader, db: Db, request: Request) -> Response:
    await _managed(db, actor, source_id)
    await service.remove(db, Who.of(actor), source_id, request_ip(request))
    return Response(status_code=204)


@router.put("/settings", response_model=schemas.ReviewIn)
async def settings(data: schemas.ReviewIn, actor: Manager, db: Db) -> schemas.ReviewIn:
    """Whether new sources wait for approval before AI uses them."""
    await service.set_require_review(db, Who.of(actor), data.requireReview)
    return data


@router.get("/semantic", response_model=schemas.SemanticOut)
async def semantic(actor: Reader, db: Db) -> schemas.SemanticOut:
    """Whether search by meaning is on, how many passages are embedded, or which keys it needs."""
    return await service.semantic(db)


@router.post("/search", response_model=schemas.SearchOut)
async def search(data: schemas.SearchIn, actor: Reader, db: Db) -> schemas.SearchOut:
    """Free: matching passages only, no model."""
    return await service.search(
        db,
        data.q,
        areas.scope(data.area, actor.permissions),
        await _hidden(db, actor),
        list(actor.permissions),
    )


@router.post("/ask", response_model=schemas.AskOut)
async def ask(data: schemas.SearchIn, actor: Reader, db: Db) -> schemas.AskOut:
    """The test box: matching passages always, and an AI answer citing them when the company
    has an AI key and something matched."""
    return await service.ask(
        db,
        data.q,
        areas.scope(data.area, actor.permissions),
        await _hidden(db, actor),
        list(actor.permissions),
    )


@router.post("/chats/{conversation_id}/suggest", response_model=schemas.SuggestOut)
async def chat_suggest(conversation_id: Identifier, actor: Sender, db: Db) -> schemas.SuggestOut:
    """A suggested reply grounded in the company's knowledge and catalogue, with the sources it
    used. It only fills the agent's reply box; it is never sent by itself."""
    thread = await chats.get_conversation(db, actor, conversation_id)
    hidden = await chats.hidden_from(db, actor)
    text, sources = await assist.suggest_with_sources(db, thread, hidden)
    # Read by the agent before it is sent: as the chat itself reads for them.
    suggested = schemas.SuggestOut(text=text, sources=sources)
    return chats.as_read(suggested, hidden)
