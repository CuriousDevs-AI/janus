import asyncio
import logging
import time
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import (
    APIRouter,
    BackgroundTasks,
    File,
    Form,
    Header,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse
from pydantic import Field

from janus_api.core import email
from janus_api.core.db import session_factory
from janus_api.core.deps import CurrentActor, Db
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.push import service as push
from janus_api.team import schemas, service

router = APIRouter(prefix="/v1/team", tags=["Team chat"])
log = logging.getLogger(__name__)
IdempotencyKey = Annotated[str, Header(min_length=1, max_length=80)]
Limit = Annotated[int, Field(ge=1, le=100)]
MAX_UPLOAD = 5 * 1024 * 1024


@router.get("/channels", response_model=list[schemas.SpaceOut])
async def channels(actor: CurrentActor, db: Db) -> list[schemas.SpaceOut]:
    return await service.list_channels(db, actor)


@router.post("/channels", response_model=schemas.SpaceOut, status_code=201)
async def create_channel(data: schemas.ChannelIn, actor: CurrentActor, db: Db) -> schemas.SpaceOut:
    return await service.create_channel(db, actor, data)


@router.post("/channels/{space_id}/join", response_model=schemas.SpaceOut)
async def join(space_id: int, actor: CurrentActor, db: Db) -> schemas.SpaceOut:
    return await service.join_channel(db, actor, space_id)


@router.post("/channels/{space_id}/leave", response_model=schemas.SpaceOut)
async def leave(space_id: int, actor: CurrentActor, db: Db) -> schemas.SpaceOut:
    return await service.leave_channel(db, actor, space_id)


@router.get("/conversations", response_model=list[schemas.SpaceOut])
async def conversations(actor: CurrentActor, db: Db) -> list[schemas.SpaceOut]:
    return await service.list_conversations(db, actor)


@router.post("/notes", response_model=schemas.SpaceOut)
async def my_notes(actor: CurrentActor, db: Db) -> schemas.SpaceOut:
    return await service.my_notes(db, actor)


@router.post("/conversations", response_model=schemas.SpaceOut, status_code=201)
async def open_conversation(
    data: schemas.DirectIn, actor: CurrentActor, db: Db, response: Response
) -> schemas.SpaceOut:
    space, created = await service.open_conversation(db, actor, data)
    if not created:
        response.status_code = 200
    return space


@router.get("/spaces/{space_id}/messages", response_model=list[schemas.MessageOut])
async def messages(
    space_id: int,
    actor: CurrentActor,
    db: Db,
    before_id: Annotated[int, Field(ge=0)] = 0,
    limit: Limit = 50,
) -> list[schemas.MessageOut]:
    return await service.list_messages(db, actor, space_id, before_id, limit)


@router.post("/spaces/{space_id}/messages", response_model=schemas.MessageOut, status_code=201)
async def post(
    space_id: int,
    data: schemas.MessageIn,
    actor: CurrentActor,
    db: Db,
    response: Response,
    idempotency_key: IdempotencyKey,
    background: BackgroundTasks,
) -> schemas.MessageOut:
    message, created = await service.post_message(db, actor, space_id, data, idempotency_key)
    if not created:
        response.status_code = 200
    else:
        await _mail_after(db, actor, message, background)
    return message


async def _send_mail(mail: list[tuple[str, str, str]]) -> None:
    """Sends a post's emails after the response, so a slow mail server never holds up the chat."""
    sender = email.get_sender()
    for recipient, subject, body in mail:
        try:
            await sender.send(recipient, subject, body)
        except Exception:  # one bad address or a mail outage must not stop the rest
            log.warning("team post email failed", exc_info=True)


async def _mail_after(
    db: Db, actor: CurrentActor, message: schemas.MessageOut, background: BackgroundTasks
) -> None:
    """After a new post: its emails, and a push to the browsers of the people it is for."""
    mail = await service.mail_for(db, actor, message)
    if mail:
        background.add_task(_send_mail, mail)
    url = f"/team?space={message.spaceId}&workspace=team-chat"
    if message.kind == "announcement":
        background.add_task(
            push.send_to_people,
            actor.session.tenant_id,
            None,
            actor.user.id,
            {
                "title": message.title or "New announcement",
                "body": f"{actor.user.name}: {(message.body or '')[:180]}",
                "url": url,
                "tag": f"announcement-{message.id}",
            },
        )
    elif message.kind == "kudos" and message.kudos:
        background.add_task(
            push.send_to_people,
            actor.session.tenant_id,
            [message.kudos.to.id],
            actor.user.id,
            {
                "title": f"{actor.user.name} gave you kudos",
                "body": (message.body or "")[:180],
                "url": url,
                "tag": f"kudos-{message.id}",
            },
        )
    elif message.kind == "meeting":
        background.add_task(
            push.send_to_people,
            actor.session.tenant_id,
            None,
            actor.user.id,
            {
                "title": message.title or "New meeting scheduled",
                "body": f"{actor.user.name}: {(message.body or '')[:180]}",
                "url": url,
                "tag": f"meeting-{message.id}",
            },
        )


@router.post("/spaces/{space_id}/posts", response_model=schemas.MessageOut, status_code=201)
async def post_kind(
    space_id: int,
    data: schemas.PostIn,
    actor: CurrentActor,
    db: Db,
    response: Response,
    idempotency_key: IdempotencyKey,
    background: BackgroundTasks,
) -> schemas.MessageOut:
    message, created = await service.create_post(db, actor, space_id, data, idempotency_key)
    if not created:
        response.status_code = 200
    else:
        await _mail_after(db, actor, message, background)
    return message


@router.post("/messages/{message_id}/respond", response_model=schemas.MessageOut)
async def respond(
    message_id: int, data: schemas.RespondIn, actor: CurrentActor, db: Db
) -> schemas.MessageOut:
    return await service.respond(db, actor, message_id, data)


@router.get("/announcements", response_model=list[schemas.AnnouncementOut])
async def announcements(
    actor: CurrentActor, db: Db, after: Annotated[int, Query(ge=0)] = 0
) -> list[schemas.AnnouncementOut]:
    return await service.latest_announcements(db, actor, after, 5)


@router.post("/spaces/{space_id}/read", status_code=204)
async def read(space_id: int, data: schemas.ReadIn, actor: CurrentActor, db: Db) -> Response:
    await service.mark_read(db, actor, space_id, data)
    return Response(status_code=204)


@router.get("/messages/{message_id}/replies", response_model=list[schemas.MessageOut])
async def replies(
    message_id: int, actor: CurrentActor, db: Db, limit: Limit = 50
) -> list[schemas.MessageOut]:
    return await service.list_replies(db, actor, message_id, limit)


@router.patch("/messages/{message_id}", response_model=schemas.MessageOut)
async def edit(
    message_id: int, data: schemas.MessageEdit, actor: CurrentActor, db: Db
) -> schemas.MessageOut:
    return await service.edit_message(db, actor, message_id, data)


@router.delete("/messages/{message_id}", response_model=schemas.MessageOut)
async def delete(message_id: int, actor: CurrentActor, db: Db) -> schemas.MessageOut:
    return await service.delete_message(db, actor, message_id)


@router.post("/messages/{message_id}/reactions", response_model=schemas.MessageOut)
async def add_reaction(
    message_id: int, data: schemas.ReactionIn, actor: CurrentActor, db: Db
) -> schemas.MessageOut:
    return await service.react(db, actor, message_id, data.emoji)


@router.post("/messages/{message_id}/reactions/remove", response_model=schemas.MessageOut)
async def remove_reaction(
    message_id: int, data: schemas.ReactionIn, actor: CurrentActor, db: Db
) -> schemas.MessageOut:
    return await service.unreact(db, actor, message_id, data.emoji)


@router.post("/messages/{message_id}/pin", response_model=schemas.MessageOut)
async def pin(message_id: int, actor: CurrentActor, db: Db) -> schemas.MessageOut:
    return await service.pin_message(db, actor, message_id)


@router.post("/messages/{message_id}/unpin", response_model=schemas.MessageOut)
async def unpin(message_id: int, actor: CurrentActor, db: Db) -> schemas.MessageOut:
    return await service.unpin_message(db, actor, message_id)


@router.get("/spaces/{space_id}/pinned", response_model=list[schemas.MessageOut])
async def pinned(space_id: int, actor: CurrentActor, db: Db) -> list[schemas.MessageOut]:
    return await service.pinned_messages(db, actor, space_id)


@router.post("/channels/{space_id}/members", response_model=schemas.SpaceOut, status_code=201)
async def add_member(
    space_id: int, data: schemas.AddMemberIn, actor: CurrentActor, db: Db
) -> schemas.SpaceOut:
    return await service.add_member(db, actor, space_id, data.user_id)


@router.delete("/channels/{space_id}/members/{user_id}", response_model=schemas.SpaceOut)
async def remove_member(
    space_id: int, user_id: int, actor: CurrentActor, db: Db
) -> schemas.SpaceOut:
    return await service.remove_member(db, actor, space_id, user_id)


@router.post("/spaces/{space_id}/members", response_model=schemas.SpaceOut, status_code=201)
async def add_space_member(
    space_id: int, data: schemas.AddMemberIn, actor: CurrentActor, db: Db
) -> schemas.SpaceOut:
    return await service.add_member(db, actor, space_id, data.user_id)


@router.delete("/spaces/{space_id}/members/{user_id}", response_model=schemas.SpaceOut)
async def remove_space_member(
    space_id: int, user_id: int, actor: CurrentActor, db: Db
) -> schemas.SpaceOut:
    return await service.remove_member(db, actor, space_id, user_id)


@router.post("/spaces/{space_id}/favourite", status_code=200)
async def toggle_favourite(space_id: int, actor: CurrentActor, db: Db) -> dict[str, bool]:
    active = await service.toggle_favourite(db, actor, space_id)
    return {"favourite": active}


@router.post("/spaces/{space_id}/mute", status_code=200)
async def toggle_mute(space_id: int, actor: CurrentActor, db: Db) -> dict[str, bool]:
    active = await service.toggle_mute(db, actor, space_id)
    return {"muted": active}


@router.get("/spaces/{space_id}/detail", response_model=schemas.SpaceDetailOut)
async def get_space_detail(space_id: int, actor: CurrentActor, db: Db) -> schemas.SpaceDetailOut:
    return await service.space_detail(db, actor, space_id)


@router.patch("/spaces/{space_id}/topic", status_code=204)
async def patch_topic(space_id: int, data: schemas.TopicIn, actor: CurrentActor, db: Db) -> None:
    await service.update_topic(db, actor, space_id, data)


@router.patch("/spaces/{space_id}/settings", response_model=schemas.SpaceOut)
async def update_settings(
    space_id: int, data: schemas.SpaceSettingsIn, actor: CurrentActor, db: Db
) -> schemas.SpaceOut:
    return await service.update_space_settings(db, actor, space_id, data.name, data.topic)


@router.get("/spaces/{space_id}/media", response_model=list[schemas.AttachmentGalleryOut])
async def space_media(
    space_id: int,
    actor: CurrentActor,
    db: Db,
    kind: str = Query(default="all", pattern="^(all|images|docs)$"),
    limit: Limit = 50,
) -> list[schemas.AttachmentGalleryOut]:
    return await service.space_media(db, actor, space_id, kind, limit)


@router.post("/messages/{message_id}/save", response_model=schemas.MessageOut)
async def save_msg(message_id: int, actor: CurrentActor, db: Db) -> schemas.MessageOut:
    return await service.save_message(db, actor, message_id)


@router.post("/messages/{message_id}/unsave", response_model=schemas.MessageOut)
async def unsave_msg(message_id: int, actor: CurrentActor, db: Db) -> schemas.MessageOut:
    return await service.unsave_message(db, actor, message_id)


@router.get("/saved", response_model=list[schemas.MessageOut])
async def saved(actor: CurrentActor, db: Db, limit: Limit = 50) -> list[schemas.MessageOut]:
    return await service.saved_messages(db, actor, limit)


@router.get("/threads", response_model=list[schemas.MessageOut])
async def threads(actor: CurrentActor, db: Db, limit: Limit = 30) -> list[schemas.MessageOut]:
    return await service.my_threads(db, actor, limit)


@router.post("/messages/{message_id}/seen")
async def mark_seen(message_id: int, actor: CurrentActor, db: Db) -> dict[str, object]:
    return await service.mark_seen(db, actor, message_id)


@router.get("/messages/{message_id}/seen")
async def seen_by(message_id: int, actor: CurrentActor, db: Db) -> list[dict[str, object]]:
    return await service.seen_by(db, actor, message_id)


@router.get("/messages/{message_id}/info", response_model=schemas.MessageInfoOut)
async def message_info(message_id: int, actor: CurrentActor, db: Db) -> schemas.MessageInfoOut:
    return await service.message_info(db, actor, message_id)


@router.post(
    "/messages/{message_id}/forward",
    response_model=schemas.MessageOut,
    status_code=201,
)
async def forward(
    message_id: int,
    data: schemas.ForwardIn,
    actor: CurrentActor,
    db: Db,
    idempotency_key: IdempotencyKey,
) -> schemas.MessageOut:
    return await service.forward_message(
        db,
        actor,
        message_id,
        data.to_space_id,
        idempotency_key,
    )


@router.get("/voice/{space_id}/history", response_model=list[schemas.CallEventOut])
async def voice_history(
    space_id: int, actor: CurrentActor, db: Db, limit: Limit = 50
) -> list[schemas.CallEventOut]:
    return await service.call_history(db, actor, space_id, limit)


@router.get("/people", response_model=list[schemas.PersonOut])
async def people(actor: CurrentActor, db: Db) -> list[schemas.PersonOut]:
    return await service.list_people(db, actor)


@router.post("/heartbeat", status_code=204)
async def heartbeat(actor: CurrentActor, db: Db) -> Response:
    await service.heartbeat(db, actor)
    return Response(status_code=204)


@router.get("/presence", response_model=list[schemas.PresenceOut])
async def presence(actor: CurrentActor, db: Db) -> list[schemas.PresenceOut]:
    return await service.get_presence(db, actor)


@router.post("/status", response_model=schemas.PresenceOut)
async def set_status(data: schemas.StatusIn, actor: CurrentActor, db: Db) -> schemas.PresenceOut:
    return await service.set_status(db, actor, data)


@router.post("/typing", status_code=204)
async def typing(data: schemas.TypingIn, actor: CurrentActor, db: Db) -> Response:
    await service.ensure_readable(db, actor, data.space_id)
    service.start_typing(actor.session.tenant_id, actor.user.id, data.space_id)
    return Response(status_code=204)


@router.get("/typing/{space_id}")
async def who_typing(space_id: int, actor: CurrentActor, db: Db) -> dict[str, object]:
    await service.ensure_readable(db, actor, space_id)
    uids = service.get_typing_users(actor.session.tenant_id, space_id, exclude=actor.user.id)
    if not uids:
        return {"typing": []}
    people = await service.list_people(db, actor)
    by_id = {p.id: p.name for p in people}
    return {"typing": [{"userId": uid, "name": by_id[uid]} for uid in uids if uid in by_id]}


@router.post(
    "/spaces/{space_id}/schedule",
    response_model=schemas.ScheduledOut,
    status_code=201,
)
async def schedule_message(
    space_id: int,
    data: schemas.ScheduleIn,
    actor: CurrentActor,
    db: Db,
) -> schemas.ScheduledOut:
    return await service.schedule_message(db, actor, space_id, data)


@router.get("/scheduled", response_model=list[schemas.ScheduledOut])
async def list_scheduled(actor: CurrentActor, db: Db) -> list[schemas.ScheduledOut]:
    return await service.list_scheduled(db, actor)


@router.delete("/scheduled/{scheduled_id}", status_code=204)
async def cancel_scheduled(scheduled_id: int, actor: CurrentActor, db: Db) -> Response:
    await service.cancel_scheduled(db, actor, scheduled_id)
    return Response(status_code=204)


@router.get("/link-preview")
async def link_preview(
    url: Annotated[str, Query(min_length=10, max_length=2000)],
    actor: CurrentActor,
) -> dict[str, str]:
    return service.fetch_link_preview(url)


@router.post("/spaces/{space_id}/files", response_model=schemas.MessageOut, status_code=201)
async def upload(
    space_id: int,
    actor: CurrentActor,
    db: Db,
    response: Response,
    idempotency_key: IdempotencyKey,
    file: Annotated[UploadFile, File()],
    body: Annotated[str, Form()] = "",
) -> schemas.MessageOut:
    data = await file.read(MAX_UPLOAD + 1)
    message, created = await service.post_file(
        db, actor, space_id, body, file.filename, data, idempotency_key
    )
    if not created:
        response.status_code = 200
    return message


@router.get("/attachments/{attachment_id}")
async def download(attachment_id: int, actor: CurrentActor, db: Db) -> Response:
    attachment = await service.get_attachment(db, actor, attachment_id)
    image = attachment.content_type in service.IMAGE_TYPES
    disposition = "inline" if image else "attachment"
    name = quote(attachment.filename)
    return Response(
        content=attachment.data,
        media_type=attachment.content_type,
        headers={
            # Images show inline; everything else downloads. Nothing is sniffed into another type.
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{name}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-cache",
        },
    )


@router.get("/search", response_model=list[schemas.SearchHit])
async def find_messages(
    actor: CurrentActor,
    db: Db,
    q: str = Query(min_length=2, max_length=100),
    limit: Limit = 20,
    from_user: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    space_id: int | None = None,
) -> list[schemas.SearchHit]:
    return await service.search(
        db,
        actor,
        q.strip(),
        limit,
        from_user=from_user,
        date_from=date_from,
        date_to=date_to,
        space_id=space_id,
    )


# ---- Voice calls -------------------------------------------------------------------------------


@router.get("/ice-servers", response_model=schemas.IceConfigOut)
async def ice_servers(actor: CurrentActor) -> schemas.IceConfigOut:
    return service.ice_config(actor)


@router.get("/voice/{space_id}", response_model=schemas.CallOut)
async def call(space_id: int, actor: CurrentActor, db: Db) -> schemas.CallOut:
    return await service.call(db, actor, space_id)


@router.post("/voice/{space_id}/join", response_model=schemas.CallOut)
async def join_call(space_id: int, actor: CurrentActor, db: Db) -> schemas.CallOut:
    return await service.join_call(db, actor, space_id)


@router.post("/voice/{space_id}/leave", response_model=schemas.CallOut)
async def leave_call(space_id: int, actor: CurrentActor, db: Db) -> schemas.CallOut:
    return await service.leave_call(db, actor, space_id)


@router.post("/voice/{space_id}/state", response_model=schemas.CallOut)
async def call_state(
    space_id: int, data: schemas.VoiceStateIn, actor: CurrentActor, db: Db
) -> schemas.CallOut:
    return await service.set_call_state(db, actor, space_id, data)


@router.post("/voice/{space_id}/signal", status_code=204)
async def signal(space_id: int, data: schemas.SignalIn, actor: CurrentActor, db: Db) -> Response:
    await service.send_signal(db, actor, space_id, data)
    return Response(status_code=204)


@router.get("/voice/{space_id}/signals", response_model=list[schemas.SignalOut])
async def signals(
    space_id: int,
    actor: CurrentActor,
    db: Db,
    after: int = Query(default=0, ge=0),
) -> list[schemas.SignalOut]:
    return await service.signals(db, actor, space_id, after)


CALL_STREAM_SECONDS = 300.0
CALL_POLL_SECONDS = 0.4
CALL_TOUCH_SECONDS = 5.0
CALL_PRUNE_SECONDS = 30.0
CALL_HEARTBEAT_SECONDS = 15.0


async def _call_events(
    request: Request, tenant_id: int, user_id: int, space_id: int, after: int
) -> AsyncIterator[str]:
    """Pushes who is in the call when it changes, and the WebRTC messages for this person.

    The stream keeps the person in the call; when it stops, they drop out after a short while. It
    ends after CALL_STREAM_SECONDS and the browser reconnects with Last-Event-ID, so no message is
    missed or repeated.
    """
    last = after
    snapshot = ""
    started = time.monotonic()
    touched = pruned = 0.0
    quiet = 0.0
    yield "retry: 2000\n\n"
    while time.monotonic() - started < CALL_STREAM_SECONDS:
        if await request.is_disconnected():
            return
        now = time.monotonic()
        try:
            async with session_factory()() as db:
                await set_context(db, tenant_id=tenant_id, user_id=user_id)
                if now - touched >= CALL_TOUCH_SECONDS:
                    if not await service.touch_presence(db, user_id, space_id):
                        await db.commit()
                        yield "event: closed\ndata: {}\n\n"
                        return
                    touched = now
                if now - pruned >= CALL_PRUNE_SECONDS:
                    await service.prune_call(db, space_id)
                    pruned = now
                fresh = await service.signals_for(db, user_id, space_id, last)
                people = await service.call_people(db, space_id)
                await db.commit()
        except ApiError:
            yield "event: closed\ndata: {}\n\n"
            return
        for item in fresh:
            last = int(item.id)
            yield f"id: {item.id}\nevent: signal\ndata: {item.model_dump_json()}\n\n"
        current = schemas.CallOut(spaceId=str(space_id), participants=people).model_dump_json()
        if current != snapshot:
            snapshot = current
            yield f"event: presence\ndata: {current}\n\n"
        quiet = 0.0 if fresh else quiet + CALL_POLL_SECONDS
        if quiet >= CALL_HEARTBEAT_SECONDS:
            yield ": keep-alive\n\n"
            quiet = 0.0
        await asyncio.sleep(CALL_POLL_SECONDS)


@router.get("/voice/{space_id}/stream")
async def call_stream(
    space_id: int,
    request: Request,
    actor: CurrentActor,
    db: Db,
    after: int = Query(default=0, ge=0),
) -> StreamingResponse:
    """Server-sent events for a call. Join the call first."""
    await service.signals(db, actor, space_id, 0)
    resume = request.headers.get("last-event-id", "")
    start = int(resume) if resume.isdigit() else after
    return StreamingResponse(
        _call_events(request, actor.session.tenant_id, actor.user.id, space_id, start),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
