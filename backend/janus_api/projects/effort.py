"""Typed hours, allocations and change requests for a project record.

Logging hours needs projects:manage or the person's own hours. Allocations and change decisions need
projects:manage. A change cannot be decided by the person who asked for it, and approving one
moves the project's budget and end date, and draws or releases the difference on its budget line.
Hours are capped at 12 a day per person, across all projects.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from janus_api.audit import service as audit
from janus_api.audit.models import AuditLog
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.money import rupees_to_paise
from janus_api.finance import service as finance
from janus_api.org import service as org_service
from janus_api.projects.effort_models import ProjectAllocation, ProjectChange, ProjectTimesheet
from janus_api.projects.models import Project
from janus_api.projects.planning import _project, budgeted
from janus_api.timeline.service import record_event

router = APIRouter(prefix="/v1/project-records", tags=["Project effort"])
Manage = Annotated[Actor, Depends(require("projects:manage"))]


class TimesheetOut(BaseModel):
    user_id: str
    work_on: date
    hours: Decimal
    note: str


class HoursLog(BaseModel):
    user_id: str
    work_on: date
    hours: Decimal = Field(gt=0, le=12)
    note: str = Field(default="", max_length=300)


class AllocationSet(BaseModel):
    user_id: str
    percent: int = Field(ge=0, le=100)


class AllocationOut(BaseModel):
    user_id: str
    percent: int


class ChangeCreate(BaseModel):
    description: str = Field(min_length=5, max_length=300)
    budget_change: Decimal = Field(ge=Decimal("-999999999999"), le=Decimal("999999999999"))
    day_change: int = Field(ge=-3650, le=3650)
    # The change's id on the screen that kept it before changes were saved here. Screens send such
    # a change on their own, so several can send the same one.
    screen_id: str | None = Field(default=None, min_length=1, max_length=80)


class ChangeOut(BaseModel):
    id: str
    project_key: str
    description: str
    budget_change: Decimal
    day_change: int
    status: str
    requested_by: str
    requested_by_name: str
    decided_by: str | None
    decided_by_name: str | None
    # What approving it drew or released on the project's budget line.
    budget_move: finance.MovementOut | None = None


class ChangeDecision(BaseModel):
    approve: bool


async def _active_user(db: Db, tenant_id: int, user_id: str) -> int:
    try:
        value = int(user_id)
    except ValueError as error:
        raise ApiError("invalid_user", "Choose a person from the company.", 422) from error
    if not await org_service.active_member(db, tenant_id, value):
        raise ApiError("not_in_company", "That person is not an active member of the company.", 422)
    return value


async def _change_out(db: Db, row: ProjectChange, project_key: str) -> ChangeOut:
    ids = {row.requested_by, row.decided_by or row.requested_by}
    rows = await db.execute(select(User.id, User.name).where(User.id.in_(ids)))
    names: dict[int, str] = {user_id: name for user_id, name in rows.all()}
    return _change_row(row, project_key, names)


def _change_row(row: ProjectChange, project_key: str, names: dict[int, str]) -> ChangeOut:
    return ChangeOut(
        id=str(row.id),
        project_key=project_key,
        description=row.description,
        budget_change=row.budget_change,
        day_change=row.day_change,
        status=row.status,
        requested_by=str(row.requested_by),
        requested_by_name=names.get(row.requested_by, ""),
        decided_by=str(row.decided_by) if row.decided_by else None,
        decided_by_name=names.get(row.decided_by) if row.decided_by else None,
    )


@router.get("/changes", response_model=list[ChangeOut])
async def list_changes(
    actor: Manage, db: Db, limit: int = Query(default=200, ge=1, le=500)
) -> list[ChangeOut]:
    """The company's latest change requests, newest first, with who asked and who decided."""
    requester = User.__table__.alias("requester")
    decider = User.__table__.alias("decider")
    rows = await db.execute(
        select(ProjectChange, Project.external_key, requester.c.name, decider.c.name)
        .join(Project, Project.id == ProjectChange.project_id)
        .join(requester, requester.c.id == ProjectChange.requested_by)
        .outerjoin(decider, decider.c.id == ProjectChange.decided_by)
        .where(ProjectChange.tenant_id == actor.session.tenant_id)
        .order_by(ProjectChange.id.desc())
        .limit(limit)
    )
    return [
        _change_row(
            row, key, {row.requested_by: asked, **({row.decided_by: decided} if decided else {})}
        )
        for row, key, asked, decided in rows.all()
    ]


@router.post("/{project_key}/hours", response_model=TimesheetOut, status_code=201)
async def log_hours(
    project_key: str, data: HoursLog, actor: Manage, db: Db, request: Request
) -> TimesheetOut:
    tenant_id = actor.session.tenant_id
    project = await _project(db, tenant_id, project_key)
    user_id = await _active_user(db, tenant_id, data.user_id)
    already = (
        await db.scalars(
            select(ProjectTimesheet.hours).where(
                ProjectTimesheet.tenant_id == tenant_id,
                ProjectTimesheet.user_id == user_id,
                ProjectTimesheet.work_on == data.work_on,
            )
        )
    ).all()
    if sum(already) + data.hours > 12:
        raise ApiError("day_over_12", "A person cannot log more than 12 hours on one day.", 422)
    row = ProjectTimesheet(
        tenant_id=tenant_id,
        project_id=project.id,
        user_id=user_id,
        work_on=data.work_on,
        hours=data.hours,
        note=data.note.strip(),
        logged_by=actor.user.id,
    )
    db.add(row)
    await db.flush()
    audit.record(
        db,
        "project.hours_logged",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"project_key": project_key, "person": user_id},
    )
    return TimesheetOut(user_id=str(user_id), work_on=row.work_on, hours=row.hours, note=row.note)


@router.put("/{project_key}/allocations", response_model=AllocationOut)
async def set_allocation(
    project_key: str, data: AllocationSet, actor: Manage, db: Db, request: Request
) -> AllocationOut:
    tenant_id = actor.session.tenant_id
    project = await _project(db, tenant_id, project_key)
    user_id = await _active_user(db, tenant_id, data.user_id)
    row = await db.scalar(
        select(ProjectAllocation).where(
            ProjectAllocation.project_id == project.id,
            ProjectAllocation.user_id == user_id,
        )
    )
    if row is None:
        row = ProjectAllocation(
            tenant_id=tenant_id, project_id=project.id, user_id=user_id, percent=data.percent
        )
        db.add(row)
    else:
        row.percent = data.percent
    audit.record(
        db,
        "project.allocation_set",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"project_key": project_key, "person": user_id, "percent": data.percent},
    )
    await db.flush()
    return AllocationOut(user_id=str(user_id), percent=row.percent)


async def _sent_before(
    db: Db, project: Project, user_id: int, screen_id: str
) -> ProjectChange | None:
    """The change this person already sent from a screen's own copy, whatever became of it."""
    change_id = await db.scalar(
        select(AuditLog.details["change_id"].as_integer())
        .where(
            AuditLog.tenant_id == project.tenant_id,
            AuditLog.user_id == user_id,
            AuditLog.action == "project.change_requested",
            AuditLog.details["project_key"].astext == project.external_key,
            AuditLog.details["screen_id"].astext == screen_id,
        )
        .limit(1)
    )
    return None if change_id is None else await db.get(ProjectChange, change_id)


@router.post("/{project_key}/changes", response_model=ChangeOut, status_code=201)
async def request_change(
    project_key: str,
    data: ChangeCreate,
    actor: Manage,
    db: Db,
    request: Request,
    response: Response,
) -> ChangeOut:
    tenant_id = actor.session.tenant_id
    project = await _project(db, tenant_id, project_key)
    details: dict[str, str | int | bool] = {"project_key": project_key}
    if data.screen_id is not None:
        # Locked, so the same change sent twice at once is seen by the second.
        await db.refresh(project, with_for_update=True)
        sent = await _sent_before(db, project, actor.user.id, data.screen_id)
        if sent is not None:
            response.status_code = 200
            return await _change_out(db, sent, project_key)
        details["screen_id"] = data.screen_id
    row = ProjectChange(
        tenant_id=tenant_id,
        project_id=project.id,
        description=data.description.strip(),
        budget_change=data.budget_change,
        day_change=data.day_change,
        status="pending",
        requested_by=actor.user.id,
    )
    db.add(row)
    await db.flush()
    audit.record(
        db,
        "project.change_requested",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={**details, "change_id": row.id},
    )
    return await _change_out(db, row, project_key)


@router.post("/{project_key}/changes/{change_id}/decision", response_model=ChangeOut)
async def decide_change(
    project_key: str,
    change_id: int,
    data: ChangeDecision,
    actor: Manage,
    db: Db,
    request: Request,
) -> ChangeOut:
    tenant_id = actor.session.tenant_id
    project = await _project(db, tenant_id, project_key)
    # Locked, so two people deciding at once cannot both move the budget.
    row = await db.scalar(
        select(ProjectChange)
        .where(ProjectChange.project_id == project.id, ProjectChange.id == change_id)
        .with_for_update()
    )
    if row is None:
        raise ApiError("not_found", "Change request not found.", 404)
    if row.status != "pending":
        raise ApiError("decided", "This change has already been decided.", 409)
    if row.requested_by == actor.user.id:
        raise ApiError("self_decision", "The person who asked for a change cannot decide it.", 403)
    moved: finance.MovementOut | None = None
    if data.approve:
        await db.refresh(project, with_for_update=True)
        if project.status == "done":
            raise ApiError("closed", "This project is closed, so its plan cannot change.", 409)
        end_on = project.end_on + timedelta(days=row.day_change)
        if end_on < project.start_on:
            raise ApiError(
                "ends_before_start", "This change would end the project before it starts.", 422
            )
        project.budget = max(Decimal(0), project.budget + row.budget_change)
        project.end_on = end_on
        if row.budget_change:
            # The project keeps holding its budget on the line. A raise the line has no room for is
            # refused, as a new project is; a cut only ever hands money back.
            moved = await finance.move_project_budget(
                db,
                actor,
                request,
                budgeted(project),
                to_paise=rupees_to_paise(project.budget),
                may_draw=row.budget_change > 0,
                reason=f"change-{change_id}",
            )
    row.status = "approved" if data.approve else "rejected"
    row.decided_by = actor.user.id
    audit.record(
        db,
        "project.change_decided",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"project_key": project_key, "change_id": change_id, "status": row.status},
    )
    await record_event(
        db,
        tenant_id,
        project_key,
        "change",
        f"{row.description} was {row.status}",
        {
            "change_id": change_id,
            "budget_change": str(row.budget_change),
            "day_change": row.day_change,
        },
    )
    await db.flush()
    out = await _change_out(db, row, project_key)
    out.budget_move = moved
    return out
