"""Calls: /v1/call-intel/… — transcription settings (settings:manage), each call's recording,
transcript, summary and insights, and the team's call insights (leads:read_own, as the person's
CRM reach allows). The audio itself is served at /v1/call-intel/audio/{signed link}, which needs
no sign-in but works for 15 minutes only and was made for someone who could see the call."""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.callintel import backfill, service
from janus_api.callintel.models import CallRecording
from janus_api.core import blobstore
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.crm.field_security import FieldSecureRoute

router = APIRouter(prefix="/v1/call-intel", tags=["Calls"], route_class=FieldSecureRoute)
public = APIRouter(prefix="/v1/call-intel/audio", tags=["Calls"])
Manager = Annotated[Actor, Depends(require("settings:manage"))]
Reader = Annotated[Actor, Depends(require("leads:read_own"))]


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=500)


@router.get("/settings")
async def get_settings(actor: Manager, db: Db) -> dict[str, Any]:
    """The company's call transcription settings and whether its AI keys can do speech."""
    return await service.settings_out(db, actor.session.tenant_id)


@router.put("/settings")
async def put_settings(
    data: service.SettingsIn, actor: Manager, db: Db, request: Request
) -> dict[str, Any]:
    return await service.update_settings(db, actor, data, request_ip(request))


@router.get("/backfill")
async def backfill_preview(
    actor: Manager,
    db: Db,
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
) -> dict[str, Any]:
    """How many older telephony calls in these days would be transcribed, and why not the rest."""
    return await backfill.preview(db, actor, backfill.RangeIn(**{"from": start, "to": end}))


@router.post("/backfill")
async def backfill_run(
    data: backfill.RangeIn, actor: Manager, db: Db, request: Request
) -> dict[str, Any]:
    """Files those calls for transcription (never one that is already filed)."""
    return await backfill.run(db, actor, data, request_ip(request))


@router.get("/calls")
async def list_calls(
    actor: Reader,
    db: Db,
    lead_id: Identifier | None = None,
    deal_id: Identifier | None = None,
    contact_id: Identifier | None = None,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[dict[str, Any]]:
    """Recorded calls the person may see, newest first, on one lead, deal or customer."""
    return await service.list_calls(
        db, actor, lead_id=lead_id, deal_id=deal_id, contact_id=contact_id, limit=limit
    )


@router.get("/calls/{recording_id}")
async def call_detail(recording_id: Identifier, actor: Reader, db: Db) -> dict[str, Any]:
    return await service.detail(db, actor, recording_id)


@router.post("/calls/{recording_id}/retry")
async def retry(
    recording_id: Identifier, actor: Reader, db: Db, request: Request
) -> dict[str, Any]:
    """Fetches and transcribes the call again (after a failure, or once an AI key is added)."""
    return await service.retry(db, actor, recording_id, request_ip(request))


@router.post("/calls/{recording_id}/audio-link")
async def audio_link(recording_id: Identifier, actor: Reader, db: Db) -> dict[str, Any]:
    """A link to play the recording that works for 15 minutes."""
    return await service.audio_link(db, actor, recording_id)


@router.post("/calls/{recording_id}/ask")
async def ask(recording_id: Identifier, data: AskIn, actor: Reader, db: Db) -> dict[str, Any]:
    """A question about this call, answered from its transcript by the company's model."""
    return await service.ask(db, actor, recording_id, data.question)


@router.get("/insights")
async def insights(
    actor: Reader,
    db: Db,
    days: int = Query(default=30, ge=7, le=365),
    rep: Identifier | None = None,
) -> dict[str, Any]:
    """Calls, connect rate, talk time and trackers per rep, and the weekly trend. A rep sees
    their own calls; a manager their team's."""
    return await service.team_insights(db, actor, days=days, rep=rep)


def _range(header: str | None, size: int) -> tuple[int, int] | None:
    if not header or not header.startswith("bytes="):
        return None
    first, _, last = header[6:].split(",")[0].strip().partition("-")
    try:
        if first == "":
            start, end = max(0, size - int(last)), size - 1
        else:
            start, end = int(first), int(last) if last else size - 1
    except ValueError:
        return None
    if start > end or start >= size:
        raise ApiError("range_not_satisfiable", "That part of the file does not exist.", 416)
    return start, min(end, size - 1)


@public.get("/{token}")
async def audio(token: str, request: Request, db: Db) -> Response:
    recording_id, tenant_id = service.read_token(token)
    await set_context(db, tenant_id=tenant_id)
    row = await db.get(CallRecording, recording_id)
    if row is None or row.tenant_id != tenant_id or row.storage_key is None:
        raise ApiError("not_found", "This recording is not available.", 404)
    try:
        data = await blobstore.get(row.storage_key)
    except FileNotFoundError as error:
        raise ApiError("not_found", "This recording is not available.", 404) from error
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
    }
    media = row.mime_type or "audio/mpeg"
    span = _range(request.headers.get("range"), len(data))
    if span is None:
        return Response(content=data, media_type=media, headers=headers)
    start, end = span
    headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
    return StreamingResponse(
        iter([data[start : end + 1]]), status_code=206, media_type=media, headers=headers
    )
