"""AI on every record: /v1/crm/ai/records/{kind}/{id}/… for a lead, deal or customer.

Each route reads the record as the person asking, with the reach of its page: a record they may
not see is a 404. Nothing here changes a record or sends a message; a task or a logged message
is a proposal the person approves (crm/ai_actions)."""

from typing import Annotated

from fastapi import APIRouter, Depends

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, require
from janus_api.crm import ai_actions as acts
from janus_api.crm import ai_record as rec
from janus_api.crm.analytics_router import Context
from janus_api.crm.field_security import FieldSecureRoute

router = APIRouter(
    prefix="/v1/crm/ai/records",
    tags=["Janus Intelligence on records"],
    route_class=FieldSecureRoute,
)
Reader = Annotated[Actor, Depends(require("leads:read_own"))]


@router.get("/{kind}/{record_id}/brief", response_model=rec.BriefOut)
async def get_brief(
    kind: rec.RecordKind, record_id: Identifier, actor: Reader, db: Db
) -> rec.BriefOut:
    """The rules brief at once, or the AI brief kept for this record while it is unchanged."""
    return await rec.brief(db, actor, kind, record_id, write=False)


@router.post("/{kind}/{record_id}/brief", response_model=rec.BriefOut)
async def write_brief(
    kind: rec.RecordKind, record_id: Identifier, actor: Reader, db: Db
) -> rec.BriefOut:
    """The AI brief: kept when the record is unchanged, otherwise written now (one model call).
    Without a key, or when the provider fails, the rules brief with the reason."""
    return await rec.brief(db, actor, kind, record_id, write=True)


@router.post("/{kind}/{record_id}/draft", response_model=rec.DraftOut)
async def draft(
    kind: rec.RecordKind, record_id: Identifier, data: rec.DraftIn, actor: Reader, db: Db
) -> rec.DraftOut:
    """A WhatsApp message or email for the next step, to copy and send by hand."""
    return await rec.draft(db, actor, kind, record_id, data)


@router.post("/{kind}/{record_id}/task", response_model=acts.ActionOut)
async def propose_task(
    kind: rec.RecordKind, record_id: Identifier, data: rec.TaskIn, actor: Reader, db: Db
) -> acts.ActionOut:
    """The next step as a task proposal; nothing is made until it is approved."""
    return await rec.propose_task(db, actor, kind, record_id, data)


@router.post("/{kind}/{record_id}/log", response_model=acts.ActionOut)
async def propose_log(
    kind: rec.RecordKind, record_id: Identifier, data: rec.LogIn, actor: Reader, db: Db
) -> acts.ActionOut:
    """A message the person sent by hand, as a proposal to log it on the record."""
    return await rec.propose_log(db, actor, kind, record_id, data)


@router.post("/{kind}/{record_id}/ask", response_model=rec.AskOut)
async def ask(
    kind: rec.RecordKind,
    record_id: Identifier,
    data: rec.AskIn,
    c: Context,
    actor: Reader,
    db: Db,
) -> rec.AskOut:
    """A question about this record, answered with it pinned; a change becomes a proposal."""
    return await rec.ask(db, actor, c, kind, record_id, data.question)
