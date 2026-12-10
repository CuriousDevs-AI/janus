"""Janus Intelligence proposals: /v1/ai/actions. Each person sees, approves and cancels only their
own (crm/ai_actions, migration 0280); approving makes the change as they could by hand. Cards
read with the person's field access, as the records they are about."""

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict

from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, require
from janus_api.core.errors import ApiError
from janus_api.crm import ai_actions as acts
from janus_api.crm.field_security import FieldSecureRoute

router = APIRouter(
    prefix="/v1/ai/actions", tags=["Janus Intelligence actions"], route_class=FieldSecureRoute
)
Reader = Annotated[Actor, Depends(require("leads:read_own"))]


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Fields changed on the card before approving; checked again for the same kind of change.
    payload: dict[str, Any] | None = None


@router.get("", response_model=list[acts.ActionOut])
async def list_actions(
    actor: Reader,
    db: Db,
    status: acts.Status | None = None,
    ids: Annotated[str | None, Query(max_length=2000, pattern=r"^\d{1,18}(,\d{1,18})*$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[acts.ActionOut]:
    """This person's own proposals, newest first; `ids` picks those a saved chat shows."""
    wanted = [int(i) for i in ids.split(",")] if ids else None
    if wanted is not None and len(wanted) > 100:
        raise ApiError("invalid_ids", "Ask for up to 100 proposals at a time.", 422)
    return await acts.list_actions(
        db, actor, status=status, ids=wanted, limit=max(limit, len(wanted or []))
    )


@router.post("/{action_id}/approve", response_model=acts.ActionOut)
async def approve(
    action_id: Identifier,
    actor: Reader,
    db: Db,
    data: Annotated[ApproveIn | None, Body()] = None,
) -> acts.ActionOut:
    return await acts.approve(db, actor, action_id, data.payload if data else None)


@router.post("/{action_id}/reject", response_model=acts.ActionOut)
async def reject(action_id: Identifier, actor: Reader, db: Db) -> acts.ActionOut:
    return await acts.reject(db, actor, action_id)
