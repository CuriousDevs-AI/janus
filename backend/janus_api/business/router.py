# ruff: noqa: E501

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response

from janus_api.auth.service import Actor
from janus_api.business import automation_routes, export, schemas, service
from janus_api.core.deps import CurrentActor, Db, request_ip, require
from janus_api.core.errors import ApiError

router = APIRouter(prefix="/v1", tags=["Business management"])
# Workflows (automations) live in their own module, included here.
router.include_router(automation_routes.router)
Owner = Annotated[Actor, Depends(require("workspaces:manage"))]
Reports = Annotated[Actor, Depends(require("reports:read"))]
SettingsManager = Annotated[Actor, Depends(require("settings:manage"))]
Agents = Annotated[Actor, Depends(require("agents:manage"))]
Automations = Annotated[Actor, Depends(require("automations:manage"))]


@router.get("/business/setup", response_model=schemas.SetupOut)
async def setup(actor: CurrentActor, db: Db) -> schemas.SetupOut:
    return await service.get_setup(db, actor.session.tenant_id)


@router.patch("/business/setup", response_model=schemas.SetupOut)
async def update_setup(
    data: schemas.SetupUpdate, actor: Owner, db: Db, request: Request
) -> schemas.SetupOut:
    return await service.update_setup(
        db, actor.session.tenant_id, actor.user.id, data, request_ip(request)
    )


@router.get("/workspaces", response_model=list[schemas.WorkspaceOut])
async def workspaces(
    actor: CurrentActor, db: Db, include: Literal["active", "all"] = "active"
) -> list[schemas.WorkspaceOut]:
    """The business's workspaces. With include=all (for whoever manages workspaces) the switched
    off ones come too, so they can be switched on again."""
    if include == "all" and "workspaces:manage" not in actor.permissions:
        raise ApiError("forbidden", "You do not have permission for this action.", 403)
    return await service.list_workspaces(
        db, actor.session.tenant_id, actor.permissions, include_off=include == "all"
    )


@router.post("/workspaces", response_model=schemas.WorkspaceOut, status_code=201)
async def create_workspace(
    data: schemas.WorkspaceCreate, actor: Owner, db: Db, request: Request
) -> schemas.WorkspaceOut:
    return await service.create_workspace(
        db, actor.session.tenant_id, actor.user.id, data, request_ip(request)
    )


@router.post("/workspaces/{workspace_id}/deactivate", status_code=204)
async def deactivate_workspace(
    workspace_id: int, actor: Owner, db: Db, request: Request
) -> Response:
    """Switch a workspace off, keeping its records; activating it again brings them back."""
    await service.deactivate_workspace(
        db, actor.session.tenant_id, actor.user.id, workspace_id, request_ip(request)
    )
    return Response(status_code=204)


@router.get(
    "/business/export",
    response_class=Response,
    responses={200: {"content": {"application/zip": {}}}},
)
async def export_business(actor: Owner, db: Db, request: Request) -> Response:
    """Every record of the business as spreadsheets in one ZIP. Owner only; audited."""
    name, body = await export.build(db, actor.session.tenant_id, actor.user.id, request_ip(request))
    return Response(
        body,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/business/reports/summary", response_model=schemas.ReportSummary)
async def report_summary(actor: Reports, db: Db) -> schemas.ReportSummary:
    return await service.report_summary(db, actor.session.tenant_id)


@router.get("/business/structure", response_model=schemas.StructureOut)
async def structure(actor: SettingsManager, db: Db) -> schemas.StructureOut:
    """The company's departments from HR & People, with their heads and how many people each
    has, counted in the database (Business Settings → Organization Structure)."""
    return await service.structure(db, actor.session.tenant_id)
