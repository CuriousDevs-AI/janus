"""Goals API: CRUD for targets across the business."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from janus_api.auth.service import Actor
from janus_api.core.deps import Db, require
from janus_api.goals import access, schemas, service

router = APIRouter(prefix="/v1", tags=["goals"])

Reader = Annotated[Actor, Depends(require("leads:read_own"))]
GoalsManager = Annotated[Actor, Depends(require("goals:manage"))]


@router.get("/goals", response_model=list[schemas.GoalOut])
async def list_goals(
    actor: Reader,
    db: Db,
    metric: str | None = None,
    subjectKind: str | None = None,
    subjectId: Annotated[int | None, Query()] = None,
    periodKey: str | None = None,
) -> list[schemas.GoalOut]:
    found = await service.list_goals(
        db,
        actor.session.tenant_id,
        metric=metric,
        subject_kind=subjectKind,
        subject_id=subjectId,
        period_key=periodKey,
    )
    people = await access.reach(db, actor)
    return [g for g in found if access.may_see(people, g.subjectKind, g.subjectId)]


@router.post("/goals", response_model=schemas.GoalOut, status_code=201)
async def create_goal(
    data: schemas.GoalIn,
    actor: GoalsManager,
    db: Db,
) -> schemas.GoalOut:
    await access.ensure_may_set(db, actor, data.subjectKind, data.subjectId)
    return await service.upsert(db, actor.session.tenant_id, actor.user.id, data)


@router.patch("/goals/{goal_id}", response_model=schemas.GoalOut)
async def update_goal(
    goal_id: int,
    data: schemas.GoalUpdate,
    actor: GoalsManager,
    db: Db,
) -> schemas.GoalOut:
    from decimal import Decimal as D

    from janus_api.core.errors import ApiError

    g = await service.get_goal(db, actor.session.tenant_id, goal_id)
    if not g:
        raise ApiError("not_found", "Goal not found.", 404)
    await access.ensure_may_set(db, actor, g.subjectKind, g.subjectId)
    update_data = schemas.GoalIn(
        metric=g.metric,
        subjectKind=g.subjectKind,
        subjectId=g.subjectId,
        periodKey=g.periodKey,
        amount=data.amount if data.amount is not None else D(g.amount),
        allocation=data.allocation or g.allocation,
    )
    return await service.upsert(db, actor.session.tenant_id, actor.user.id, update_data)


@router.delete("/goals/{goal_id}", status_code=204)
async def delete_goal(
    goal_id: int,
    actor: GoalsManager,
    db: Db,
) -> None:
    from janus_api.core.errors import ApiError

    g = await service.get_goal(db, actor.session.tenant_id, goal_id)
    if not g:
        raise ApiError("not_found", "Goal not found.", 404)
    await access.ensure_may_set(db, actor, g.subjectKind, g.subjectId)
    ok = await service.delete_goal(db, actor.session.tenant_id, actor.user.id, goal_id)
    if not ok:
        raise ApiError("not_found", "Goal not found.", 404)
