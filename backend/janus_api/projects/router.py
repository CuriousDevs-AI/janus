"""Project records on the server: the typed source for each project's key facts.

Creating, listing and changing a project's status need projects:manage. A project is done by closing
it, which releases its unused budget; it cannot be reopened, so its history stays fixed. The owner
must be an active member of the company.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from janus_api.audit import service as audit
from janus_api.auth.service import Actor
from janus_api.core.db import session_factory
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError
from janus_api.core.money import rupees_to_paise
from janus_api.core.tenancy import set_context
from janus_api.crm import overview as crm
from janus_api.finance import service as finance
from janus_api.org import service as org_service
from janus_api.projects.models import Project
from janus_api.projects.planning import _project, budgeted
from janus_api.state.overview import project_customer
from janus_api.team import service as team
from janus_api.timeline.service import record_event

router = APIRouter(prefix="/v1/project-records", tags=["Project records"])
Manage = Annotated[Actor, Depends(require("projects:manage"))]
Billing = Annotated[Actor, Depends(require("billing:manage"))]

Status = Literal["planned", "active", "on hold", "done"]


class ProjectCreate(BaseModel):
    external_key: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=3, max_length=160)
    client: str = Field(min_length=1, max_length=160)
    owner_user_id: str | None = None
    status: Status = "planned"
    budget: Decimal = Field(ge=0, le=Decimal("999999999999"))
    start_on: date
    end_on: date

    @model_validator(mode="after")
    def dates_in_order(self) -> "ProjectCreate":
        if self.end_on < self.start_on:
            raise ValueError("The end date cannot be before the start date.")
        return self


class StatusChange(BaseModel):
    status: Status


class ProjectClose(BaseModel):
    # What the work cost: the screens keep people's hourly rates.
    cost: Decimal = Field(ge=0, le=Decimal("999999999999"))


class ProjectOut(BaseModel):
    external_key: str
    name: str
    client: str
    owner_user_id: str | None
    status: str
    budget: Decimal
    start_on: date
    end_on: date


class ProjectClosed(ProjectOut):
    # What closing released to the project's budget line, if anything.
    budget_move: finance.MovementOut | None


class CustomerStateOut(BaseModel):
    # The GST state of the linked customer, to tell IGST from CGST and SGST; null when not known.
    customerState: str | None
    # Whom a milestone is billed to: the linked customer, null when there is none to bill.
    customer: str | None
    customerCompany: str | None


def _out(row: Project) -> ProjectOut:
    return ProjectOut(
        external_key=row.external_key,
        name=row.name,
        client=row.client,
        owner_user_id=str(row.owner_user_id) if row.owner_user_id else None,
        status=row.status,
        budget=row.budget,
        start_on=row.start_on,
        end_on=row.end_on,
    )


@router.get("", response_model=list[ProjectOut])
async def list_projects(actor: Manage, db: Db) -> list[ProjectOut]:
    rows = await db.scalars(
        select(Project).where(Project.tenant_id == actor.session.tenant_id).order_by(Project.id)
    )
    return [_out(row) for row in rows.all()]


async def _sync_project_channel(
    tenant_id: int, user_id: int, project_key: str, project_name: str
) -> None:
    async with session_factory()() as db:
        await set_context(db, tenant_id=tenant_id, user_id=user_id)
        await team.sync_project_channel(db, tenant_id, user_id, project_key, project_name)


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(
    data: ProjectCreate, actor: Manage, db: Db, request: Request, background: BackgroundTasks
) -> ProjectOut:
    tenant_id = actor.session.tenant_id
    if await db.scalar(
        select(Project.id).where(
            Project.tenant_id == tenant_id, Project.external_key == data.external_key
        )
    ):
        raise ApiError("already_exists", "A project with this key already exists.", 409)
    owner_id: int | None = None
    if data.owner_user_id is not None:
        try:
            owner_id = int(data.owner_user_id)
        except ValueError as error:
            raise ApiError("invalid_owner", "Choose an owner from the company.", 422) from error
        if not await org_service.active_member(db, tenant_id, owner_id):
            raise ApiError(
                "owner_not_in_company", "That owner is not an active member of the company.", 422
            )
    row = Project(
        tenant_id=tenant_id,
        external_key=data.external_key,
        name=data.name.strip(),
        client=data.client.strip(),
        owner_user_id=owner_id,
        status=data.status,
        budget=data.budget,
        start_on=data.start_on,
        end_on=data.end_on,
        created_by=actor.user.id,
    )
    db.add(row)
    await db.flush()
    audit.record(
        db,
        "project.created",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=request_ip(request),
        details={"external_key": data.external_key},
    )
    background.add_task(
        _sync_project_channel, tenant_id, actor.user.id, data.external_key, data.name.strip()
    )
    return _out(row)


async def _set_status(db: Db, actor: Actor, request: Request, row: Project, status: Status) -> None:
    previous = row.status
    row.status = status
    audit.record(
        db,
        "project.status_changed",
        user_id=actor.user.id,
        tenant_id=row.tenant_id,
        ip=request_ip(request),
        details={"external_key": row.external_key, "from": previous, "to": status},
    )
    await record_event(
        db,
        row.tenant_id,
        row.external_key,
        "system",
        f"Status changed from {previous} to {status}",
        {"from": previous, "to": status},
    )
    await db.flush()


@router.patch("/{external_key}", response_model=ProjectOut)
async def change_status(
    external_key: str, data: StatusChange, actor: Manage, db: Db, request: Request
) -> ProjectOut:
    row = await _project(db, actor.session.tenant_id, external_key)
    if row.status == "done" and data.status != "done":
        raise ApiError("closed", "A closed project cannot be reopened.", 409)
    if data.status == "done" and row.status != "done":
        # Done alone would leave what the project did not spend drawn on its budget line for good.
        raise ApiError(
            "use_close",
            "Close the project instead, so its unused budget goes back to its budget line.",
            409,
        )
    await _set_status(db, actor, request, row, data.status)
    return _out(row)


@router.get("/{external_key}/customer-state", response_model=CustomerStateOut)
async def customer_state(
    external_key: str, actor: Manage, _billing: Billing, db: Db
) -> CustomerStateOut:
    """The name and GST state of the CRM customer this project is linked to, which the bill itself
    shows, and nothing else of theirs, for whoever bills its milestones without access to that
    customer. No project and no link read the same."""
    tenant_id = actor.session.tenant_id
    customer = await project_customer(db, tenant_id, external_key)
    billed = await crm.customer_to_bill(db, tenant_id, customer) if customer else None
    return CustomerStateOut(
        customerState=billed.state if billed else None,
        customer=billed.name if billed else None,
        customerCompany=billed.company if billed else None,
    )


@router.post("/{external_key}/close", response_model=ProjectClosed)
async def close_project(
    external_key: str, data: ProjectClose, actor: Manage, db: Db, request: Request
) -> ProjectClosed:
    """Closes a project and hands back to its budget line what it drew and did not spend."""
    row = await _project(db, actor.session.tenant_id, external_key)
    # Locked, so a change approved or a second close at the same moment waits for this one.
    await db.refresh(row, with_for_update=True)
    if row.status == "done":
        raise ApiError("closed", "This project is already closed.", 409)
    moved = await finance.move_project_budget(
        db,
        actor,
        request,
        budgeted(row),
        to_paise=rupees_to_paise(data.cost),
        may_draw=False,
        reason="close",
    )
    await _set_status(db, actor, request, row, "done")
    return ProjectClosed(**_out(row).model_dump(), budget_move=moved)
