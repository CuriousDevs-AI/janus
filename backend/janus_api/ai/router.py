import json
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from janus_api.ai import chats, schemas, service
from janus_api.ai import usage as usage_summary
from janus_api.auth.service import Actor
from janus_api.core.deps import CurrentActor, Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.crm import overview as crm
from janus_api.portfolio import overview as portfolio

router = APIRouter(prefix="/v1/ai", tags=["AI settings"])
AIManager = Annotated[Actor, Depends(require("ai:manage"))]


@router.get("/credentials", response_model=list[schemas.CredentialOut])
async def credentials(actor: AIManager, db: Db) -> list[schemas.CredentialOut]:
    return await service.list_credentials(db)


@router.put("/credentials/{provider}", response_model=schemas.CredentialOut)
async def save_credential(
    provider: schemas.Provider,
    data: schemas.CredentialPut,
    actor: AIManager,
    db: Db,
    request: Request,
) -> schemas.CredentialOut:
    return await service.put_credential(
        db, actor.session.tenant_id, actor.user.id, provider, data, request_ip(request)
    )


@router.delete("/credentials/{provider}", status_code=204)
async def remove_credential(
    provider: schemas.Provider,
    actor: AIManager,
    db: Db,
    request: Request,
) -> Response:
    await service.delete_credential(
        db, actor.session.tenant_id, actor.user.id, provider, request_ip(request)
    )
    return Response(status_code=204)


@router.post("/credentials/{provider}/test", response_model=schemas.CompletionOut)
async def test_connection(
    provider: schemas.Provider, actor: AIManager, db: Db
) -> schemas.CompletionOut:
    return await service.test_connection(db, provider)


@router.post("/setup/{provider}", response_model=schemas.SetupOut)
async def guided_setup(
    provider: schemas.Provider,
    data: schemas.SetupIn,
    actor: AIManager,
    db: Db,
    request: Request,
) -> schemas.SetupOut:
    """Turn on AI with one key: Janus lists the provider's models for it, picks the first that
    answers (or the one chosen) and saves it. Also the one-click switch from a retired model."""
    return await service.setup(
        db, actor.session.tenant_id, actor.user.id, provider, data, request_ip(request)
    )


@router.get("/status", response_model=schemas.StatusOut)
async def ai_status(actor: CurrentActor, db: Db) -> schemas.StatusOut:
    """Whether AI is on for the company, for every AI surface's "Turn on AI" card. No key."""
    return await service.status(db, "ai:manage" in actor.permissions)


@router.get("/usage/summary", response_model=usage_summary.UsageSummary)
async def usage_month(
    actor: AIManager,
    db: Db,
    month: Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")] = None,
) -> usage_summary.UsageSummary:
    """The month's AI cost over every call, by model and by use, with the monthly budgets."""
    return await usage_summary.summary(db, month)


@router.get("/quality", response_model=usage_summary.Quality)
async def ai_quality(
    actor: AIManager,
    db: Db,
    month: Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")] = None,
) -> usage_summary.Quality:
    """How each AI feature holds up for the whole company: counts only, no questions."""
    return await usage_summary.quality(db, month)


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feature: Literal[usage_summary.FEEDBACK_FEATURES]  # type: ignore[valid-type]
    helpful: bool


@router.post("/feedback", status_code=204)
async def ai_feedback(data: FeedbackIn, actor: CurrentActor, db: Db) -> Response:
    """Whether an AI answer helped. Only the verdict is kept, never the question or answer."""
    await usage_summary.feedback(
        db, actor.session.tenant_id, actor.user.id, data.feature, data.helpful
    )
    return Response(status_code=204)


@router.get("/usage", response_model=list[schemas.UsageOut])
async def usage(
    actor: AIManager,
    db: Db,
    after_id: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    order: Literal["oldest", "newest"] = "oldest",
) -> list[schemas.UsageOut]:
    """Calls one page at a time: oldest first after `after_id`, or the latest `limit` calls."""
    return await service.list_usage(db, after_id, limit, newest=order == "newest")


# ── Janus Intelligence chats: each person's own, in each workspace ──
ChatWorkspace = Annotated[str, Path(pattern=r"^[a-z][a-z-]{1,39}$")]


class ChatTurnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=8000)
    meta: dict[str, Any] = Field(default_factory=dict)


class ChatTurnOut(BaseModel):
    id: str
    question: str
    answer: str
    meta: dict[str, Any]
    createdAt: datetime


@router.get("/chats/{workspace}", response_model=list[ChatTurnOut])
async def my_chat(workspace: ChatWorkspace, actor: CurrentActor, db: Db) -> list[ChatTurnOut]:
    """Your own chat in this workspace. Nobody else can read it, owners and admins included.
    Kept as answered; read through your CRM field access as the answer reads live now: the CRM
    assistant's like every CRM answer, a Business or department chat's like a Portfolio answer."""
    as_read = crm.chat_as_read if workspace == "crm-sales" else portfolio.chat_as_read
    turns = await as_read(
        db, actor, await chats.history(db, actor.session.tenant_id, actor.user.id, workspace)
    )
    return [ChatTurnOut.model_validate(turn) for turn in turns]


@router.post("/chats/{workspace}", status_code=204)
async def keep_turn(
    workspace: ChatWorkspace, data: ChatTurnIn, actor: CurrentActor, db: Db
) -> Response:
    """Keeps a question answered on the page (Janus rules) in your own chat."""
    if len(json.dumps(data.meta)) > 20_000:
        raise ApiError("chat_too_large", "This answer is too large to keep.", 422)
    await chats.save_turn(
        db, actor.session.tenant_id, actor.user.id, workspace, data.question, data.answer, data.meta
    )
    return Response(status_code=204)


@router.delete("/chats/{workspace}", status_code=204)
async def forget_chat(workspace: ChatWorkspace, actor: CurrentActor, db: Db) -> Response:
    await chats.forget(db, actor.session.tenant_id, actor.user.id, workspace)
    return Response(status_code=204)
