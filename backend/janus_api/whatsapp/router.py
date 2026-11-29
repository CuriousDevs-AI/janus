from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Query, Request, Response, UploadFile
from fastapi.responses import PlainTextResponse, StreamingResponse

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.whatsapp import assist, ingest, live, providers, schemas, service, start

router = APIRouter(prefix="/v1", tags=["WhatsApp"])
Manager = Annotated[Actor, Depends(require("sources:manage"))]
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Sender = Annotated[Actor, Depends(require("leads:write"))]
Limit = Annotated[int, Query(ge=1, le=100)]
BeforeId = Annotated[int, Query(ge=0, le=2**63 - 1)]


@router.get("/whatsapp/connection", response_model=schemas.ConnectionOut | None)
async def connection(actor: Reader, db: Db) -> schemas.ConnectionOut | None:
    rows = await service.all_numbers(db)
    return await service.connection_out(db, rows[0]) if rows else None


@router.put("/whatsapp/connection", response_model=schemas.ConnectionOut)
async def configure(
    data: schemas.ConnectionInput, actor: Manager, db: Db, request: Request
) -> schemas.ConnectionOut:
    return await service.configure(db, actor, data, request_ip(request))


NumberId = Annotated[int | None, Query(ge=1, le=2**63 - 1)]


@router.get("/whatsapp/numbers", response_model=list[schemas.ConnectionOut])
async def numbers(actor: Reader, db: Db) -> list[schemas.ConnectionOut]:
    """Every WhatsApp number the company has connected, default first."""
    return await service.numbers_out(db)


@router.patch("/whatsapp/numbers/{number_id}", response_model=schemas.ConnectionOut)
async def update_number(
    number_id: Identifier, data: schemas.NumberUpdate, actor: Manager, db: Db
) -> schemas.ConnectionOut:
    return await service.update_number(db, actor, number_id, data)


@router.delete("/whatsapp/numbers/{number_id}", status_code=204)
async def disconnect_number(
    number_id: Identifier, actor: Manager, db: Db, request: Request
) -> Response:
    await service.disconnect_number(db, actor, number_id, request_ip(request))
    return Response(status_code=204)


@router.post("/whatsapp/numbers/{number_id}/health", response_model=schemas.ConnectionOut)
async def number_health(number_id: Identifier, actor: Manager, db: Db) -> schemas.ConnectionOut:
    return await service.check_health(db, actor, number_id)


@router.post("/whatsapp/numbers/provider", response_model=schemas.ConnectionOut, status_code=201)
async def connect_provider(
    data: schemas.ProviderConnectInput, actor: Manager, db: Db, request: Request
) -> schemas.ConnectionOut:
    """A number already on 360dialog, Gupshup, WATI, DoubleTick, AiSensy or Interakt."""
    return await service.connect_provider(db, actor, data, request_ip(request))


@router.post("/whatsapp/numbers/email", response_model=schemas.ConnectionOut, status_code=201)
async def connect_mailbox(
    data: schemas.MailboxInput, actor: Manager, db: Db, request: Request
) -> schemas.ConnectionOut:
    """An email inbox in the same chats: sends through its SMTP, receives forwarded mail."""
    return await service.connect_mailbox(db, actor, data, request_ip(request))


@router.get("/whatsapp/embedded-signup", response_model=schemas.EmbeddedSignupConfig)
async def signup_config(actor: Manager) -> schemas.EmbeddedSignupConfig:
    return service.signup_config()


@router.post("/whatsapp/embedded-signup", response_model=schemas.ConnectionOut, status_code=201)
async def embedded_signup(
    data: schemas.EmbeddedSignupInput, actor: Manager, db: Db, request: Request
) -> schemas.ConnectionOut:
    return await service.embedded_signup(db, actor, data, request_ip(request))


@router.get("/whatsapp/templates", response_model=list[schemas.TemplateOut])
async def templates(actor: Sender, db: Db, number_id: NumberId = None) -> list[schemas.TemplateOut]:
    row = await service.ensure_ready(db, await service.number(db, number_id))
    return await providers.get(row.provider).templates(providers.account_for(row))


@router.get("/whatsapp/conversations", response_model=list[schemas.ConversationOut])
async def conversations(
    actor: Reader,
    db: Db,
    before_id: BeforeId = 0,
    limit: Limit = 50,
    view: Annotated[
        Literal["mine", "unassigned", "collaborating", "mentions", "snoozed", "closed", "all"]
        | None,
        Query(),
    ] = None,
    q: Annotated[str, Query(max_length=100)] = "",
    crm_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    number_id: NumberId = None,
) -> list[schemas.ConversationOut]:
    return await service.conversations(
        db,
        actor,
        before_id=before_id,
        limit=limit,
        view=view,
        q=q,
        crm_id=crm_id,
        number_id=number_id,
    )


@router.post(
    "/whatsapp/conversations/{conversation_id}/media",
    response_model=schemas.MediaOut,
    status_code=201,
)
async def upload_media(
    conversation_id: Identifier, file: UploadFile, actor: Sender, db: Db
) -> schemas.MediaOut:
    """A photo, video, audio or document to send next (the message names it by id)."""
    data = await file.read(16 * 1024 * 1024 + 1)
    return await service.upload_media(
        db, actor, conversation_id, data, file.content_type or "", file.filename or ""
    )


@router.get("/whatsapp/media/{media_id}")
async def media_file(media_id: Identifier, actor: Reader, db: Db) -> Response:
    data, mime, filename = await service.media_file(db, actor, media_id)
    inline = mime.split("/")[0] in ("image", "video", "audio")
    disposition = "inline" if inline else "attachment"
    safe = quote(filename or f"file-{media_id}")
    return Response(
        data,
        media_type=mime or "application/octet-stream",
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{safe}",
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post(
    "/whatsapp/conversations/{conversation_id}/messages/{message_id}/react",
    response_model=schemas.MessageOut,
)
async def react(
    conversation_id: Identifier,
    message_id: Identifier,
    data: schemas.ReactInput,
    actor: Sender,
    db: Db,
) -> schemas.MessageOut:
    return await service.react(db, actor, conversation_id, message_id, data.emoji)


@router.post(
    "/whatsapp/conversations/{conversation_id}/messages/{message_id}/retry",
    response_model=schemas.MessageOut,
    status_code=202,
)
async def retry(
    conversation_id: Identifier, message_id: Identifier, actor: Sender, db: Db
) -> schemas.MessageOut:
    return await service.retry(db, actor, conversation_id, message_id)


@router.post("/whatsapp/conversations/{conversation_id}/typing", status_code=204)
async def typing(conversation_id: Identifier, actor: Sender, db: Db) -> Response:
    """Shows "typing…" to the customer (and marks their message read)."""
    await service.signal_read(db, actor, conversation_id, typing=True)
    return Response(status_code=204)


@router.post("/whatsapp/conversations/{conversation_id}/ai/suggest", response_model=schemas.AiText)
async def ai_suggest(conversation_id: Identifier, actor: Sender, db: Db) -> schemas.AiText:
    """A suggested reply for the agent to edit; never sent by itself."""
    thread = await service.get_conversation(db, actor, conversation_id)
    return schemas.AiText(text=await assist.suggest(db, thread))


@router.post("/whatsapp/conversations/{conversation_id}/ai/summary", response_model=schemas.AiText)
async def ai_summary(conversation_id: Identifier, actor: Reader, db: Db) -> schemas.AiText:
    """A short summary of the chat for a hand-over (save it as a note if useful)."""
    thread = await service.get_conversation(db, actor, conversation_id)
    return schemas.AiText(text=await assist.summarize(db, thread))


@router.get("/whatsapp/usage", response_model=schemas.UsageOut)
async def usage(actor: Reader, db: Db, number_id: NumberId = None) -> schemas.UsageOut:
    return await service.usage(db, number_id)


@router.get("/whatsapp/conversations/{conversation_id}/variables")
async def variables(conversation_id: Identifier, actor: Reader, db: Db) -> dict[str, str]:
    """CRM values for template parameters and quick replies."""
    return await service.variables(db, actor, conversation_id)


@router.get("/whatsapp/views", response_model=schemas.ViewCounts)
async def view_counts(actor: Reader, db: Db) -> schemas.ViewCounts:
    return await service.view_counts(db, actor)


@router.get("/whatsapp/agents", response_model=list[schemas.AgentOut])
async def agents(actor: Reader, db: Db) -> list[schemas.AgentOut]:
    return await service.agents(db, actor)


@router.get("/whatsapp/agent-status", response_model=schemas.AgentStatusOut)
async def agent_status(actor: Reader, db: Db) -> schemas.AgentStatusOut:
    return await service.agent_status(db, actor)


@router.put("/whatsapp/agent-status", response_model=schemas.AgentStatusOut)
async def set_agent_status(
    data: schemas.AgentStatusInput, actor: Reader, db: Db
) -> schemas.AgentStatusOut:
    return await service.set_agent_status(db, actor, data)


@router.get("/whatsapp/routing", response_model=schemas.RoutingOut)
async def routing_settings(actor: Reader, db: Db, number_id: NumberId = None) -> schemas.RoutingOut:
    return await service.routing_settings(db, number_id)


@router.put("/whatsapp/routing", response_model=schemas.RoutingOut)
async def set_routing(
    data: schemas.RoutingInput, actor: Manager, db: Db, number_id: NumberId = None
) -> schemas.RoutingOut:
    return await service.set_routing(db, actor, data, number_id)


@router.get("/whatsapp/events", response_model=schemas.ChatFeedOut)
async def events(
    actor: Reader, db: Db, after: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None
) -> schemas.ChatFeedOut:
    """Changes since `after` (the live stream's fallback and replay). Without `after` only the
    current cursor comes back, to start following from now."""
    if after is None:
        return schemas.ChatFeedOut(cursor=str(await service.last_event_id(db, actor)), events=[])
    return await service.events_after(db, actor, after)


@router.get("/whatsapp/stream")
async def stream(
    request: Request,
    actor: Reader,
    db: Db,
    after: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None,
) -> StreamingResponse:
    """Server-sent events: one `chat` event per change to a chat this person may see. Resumes
    from Last-Event-ID (or `after`), so a dropped connection misses nothing; with neither it
    starts from now."""
    resume = request.headers.get("last-event-id", "")
    start = int(resume) if resume.isdigit() else after
    if start is None:
        start = await service.last_event_id(db, actor)
    return StreamingResponse(
        live.events(request, actor, start),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/whatsapp/conversations/start", response_model=schemas.StartedConversation)
async def start_conversation(
    data: schemas.StartConversation, actor: Sender, db: Db
) -> schemas.StartedConversation:
    """A chat with a mobile number or email that is not a lead yet: finds or creates the customer
    and their lead as the number is set up, and gives the chat to the person who started it."""
    return await start.start(db, actor, data)


@router.post("/whatsapp/conversations", response_model=schemas.ConversationOut)
async def open_conversation(
    data: schemas.OpenConversation, actor: Sender, db: Db
) -> schemas.ConversationOut:
    return await service.open_conversation(
        db, actor, data.contactId, int(data.numberId) if data.numberId else None
    )


@router.get(
    "/whatsapp/contacts/{contact_id}/conversation", response_model=schemas.ConversationOut | None
)
async def contact_conversation(
    contact_id: Identifier, actor: Reader, db: Db
) -> schemas.ConversationOut | None:
    """The WhatsApp conversation with this contact, or null when the contact has not messaged."""
    rows = await service.conversations(db, actor, limit=1, contact_id=int(contact_id))
    return rows[0] if rows else None


@router.get("/whatsapp/conversations/{conversation_id}", response_model=schemas.ConversationOut)
async def conversation(
    conversation_id: Identifier, actor: Reader, db: Db
) -> schemas.ConversationOut:
    return await service.one(db, actor, conversation_id)


@router.get(
    "/whatsapp/conversations/{conversation_id}/messages", response_model=list[schemas.MessageOut]
)
async def messages(
    conversation_id: Identifier, actor: Reader, db: Db, before_id: BeforeId = 0, limit: Limit = 50
) -> list[schemas.MessageOut]:
    return await service.messages(db, actor, conversation_id, before_id, limit)


@router.post(
    "/whatsapp/conversations/{conversation_id}/messages",
    response_model=schemas.MessageOut,
    status_code=202,
)
async def send(
    conversation_id: Identifier,
    data: schemas.SendMessage,
    actor: Sender,
    db: Db,
    request: Request,
    idempotency_key: Annotated[str, Header(max_length=128)] = "",
) -> schemas.MessageOut:
    return await service.queue_message(
        db, actor, conversation_id, data, idempotency_key, request_ip(request)
    )


@router.patch(
    "/whatsapp/conversations/{conversation_id}/assign", response_model=schemas.ConversationOut
)
async def assign(
    conversation_id: Identifier, data: schemas.AssignInput, actor: Sender, db: Db
) -> schemas.ConversationOut:
    return await service.assign_conversation(
        db, actor, conversation_id, int(data.userId) if data.userId else None
    )


@router.patch(
    "/whatsapp/conversations/{conversation_id}/status", response_model=schemas.ConversationOut
)
async def update_status(
    conversation_id: Identifier, data: schemas.StatusInput, actor: Sender, db: Db
) -> schemas.ConversationOut:
    return await service.update_status(db, actor, conversation_id, data)


@router.patch(
    "/whatsapp/conversations/{conversation_id}/priority", response_model=schemas.ConversationOut
)
async def update_priority(
    conversation_id: Identifier, data: schemas.PriorityInput, actor: Sender, db: Db
) -> schemas.ConversationOut:
    return await service.update_priority(db, actor, conversation_id, data.priority)


@router.post(
    "/whatsapp/conversations/{conversation_id}/read", response_model=schemas.ConversationOut
)
async def mark_read(conversation_id: Identifier, actor: Reader, db: Db) -> schemas.ConversationOut:
    return await service.mark_read(db, actor, conversation_id)


@router.get("/whatsapp/conversations/{conversation_id}/notes", response_model=list[schemas.NoteOut])
async def list_notes(conversation_id: Identifier, actor: Reader, db: Db) -> list[schemas.NoteOut]:
    return await service.list_notes(db, actor, conversation_id)


@router.post(
    "/whatsapp/conversations/{conversation_id}/notes",
    response_model=schemas.MessageOut,
    status_code=201,
)
async def add_note(
    conversation_id: Identifier, data: schemas.NoteInput, actor: Reader, db: Db
) -> schemas.MessageOut:
    """An internal note: only the team sees it; it is never sent to the customer."""
    return await service.add_note(db, actor, conversation_id, data)


@router.post(
    "/whatsapp/conversations/{conversation_id}/members", response_model=schemas.ConversationOut
)
async def add_member(
    conversation_id: Identifier, data: schemas.MemberInput, actor: Sender, db: Db
) -> schemas.ConversationOut:
    return await service.add_collaborator(db, actor, conversation_id, int(data.userId))


@router.delete(
    "/whatsapp/conversations/{conversation_id}/members/{user_id}",
    response_model=schemas.ConversationOut | None,
)
async def remove_member(
    conversation_id: Identifier, user_id: Identifier, actor: Reader, db: Db
) -> schemas.ConversationOut | None:
    return await service.remove_collaborator(db, actor, conversation_id, user_id)


@router.get("/whatsapp/tags", response_model=list[schemas.TagOut])
async def list_tags(actor: Reader, db: Db) -> list[schemas.TagOut]:
    return await service.list_tags(db, actor.session.tenant_id)


@router.post(
    "/whatsapp/conversations/{conversation_id}/tags", response_model=schemas.ConversationOut
)
async def add_tag(
    conversation_id: Identifier, data: schemas.TagInput, actor: Sender, db: Db
) -> schemas.ConversationOut:
    return await service.add_tag(db, actor, conversation_id, data.name, data.color)


@router.delete(
    "/whatsapp/conversations/{conversation_id}/tags/{tag_id}",
    response_model=schemas.ConversationOut,
)
async def remove_tag(
    conversation_id: Identifier, tag_id: Identifier, actor: Sender, db: Db
) -> schemas.ConversationOut:
    return await service.remove_tag(db, actor, conversation_id, tag_id)


@router.get("/whatsapp/quick-replies", response_model=list[schemas.QuickReplyOut])
async def list_quick_replies(actor: Reader, db: Db) -> list[schemas.QuickReplyOut]:
    return await service.list_quick_replies(db, actor)


@router.post("/whatsapp/quick-replies", response_model=schemas.QuickReplyOut, status_code=201)
async def create_quick_reply(
    data: schemas.QuickReplyInput, actor: Sender, db: Db
) -> schemas.QuickReplyOut:
    return await service.create_quick_reply(db, actor, data)


@router.put("/whatsapp/quick-replies/{reply_id}", response_model=schemas.QuickReplyOut)
async def update_quick_reply(
    reply_id: Identifier, data: schemas.QuickReplyInput, actor: Sender, db: Db
) -> schemas.QuickReplyOut:
    return await service.update_quick_reply(db, actor, reply_id, data)


@router.delete("/whatsapp/quick-replies/{reply_id}", status_code=204)
async def delete_quick_reply(reply_id: Identifier, actor: Sender, db: Db) -> None:
    await service.delete_quick_reply(db, actor, reply_id)


@router.get("/ingest/whatsapp-app", response_class=PlainTextResponse)
async def verify_app(request: Request) -> str:
    """Meta's check of our app's callback (numbers connected with Facebook share it)."""
    return await ingest.verify_app(request)


@router.post("/ingest/whatsapp-app")
async def receive_app(db: Db, request: Request) -> dict[str, str]:
    await ingest.receive_app(db, request)
    return {"status": "received"}


@router.get("/ingest/whatsapp/{key}", response_class=PlainTextResponse)
async def verify(key: str, db: Db, request: Request) -> str:
    return await ingest.verify(db, key, request)


@router.post("/ingest/whatsapp/{key}")
async def receive(key: str, db: Db, request: Request) -> dict[str, str]:
    await ingest.receive(db, key, request)
    return {"status": "received"}
