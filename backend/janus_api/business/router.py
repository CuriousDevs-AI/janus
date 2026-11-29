# ruff: noqa: E501

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from janus_api.auth.service import Actor
from janus_api.business import automation_routes, export, schemas, service
from janus_api.core.deps import CurrentActor, Db, request_ip, require
from janus_api.org.service import membership

router = APIRouter(prefix="/v1", tags=["Business management"])
# Workflows (automations) live in their own module, included here.
router.include_router(automation_routes.router)
Owner = Annotated[Actor, Depends(require("workspaces:manage"))]
SettingsManager = Annotated[Actor, Depends(require("settings:manage"))]
Reports = Annotated[Actor, Depends(require("reports:read"))]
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
async def workspaces(actor: CurrentActor, db: Db) -> list[schemas.WorkspaceOut]:
    member, _ = await membership(db, actor.user.id, actor.session.tenant_id)
    return await service.list_workspaces(db, actor.session.tenant_id, member.id)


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


@router.get("/workspaces/{workspace_id}/members", response_model=list[schemas.WorkspaceMemberOut])
async def workspace_members(
    workspace_id: int, actor: CurrentActor, db: Db
) -> list[schemas.WorkspaceMemberOut]:
    return await service.list_workspace_members(db, actor.session.tenant_id, workspace_id)


@router.patch(
    "/workspaces/{workspace_id}/members/{membership_id}", response_model=schemas.WorkspaceMemberOut
)
async def update_workspace_member(
    workspace_id: int,
    membership_id: int,
    data: schemas.WorkspaceMemberUpdate,
    actor: Owner,
    db: Db,
    request: Request,
) -> schemas.WorkspaceMemberOut:
    return await service.update_workspace_member(
        db,
        actor.session.tenant_id,
        workspace_id,
        membership_id,
        data,
        actor.user.id,
        request_ip(request),
    )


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


# --- Business settings persistence ---


@router.get("/business/settings", response_model=list[schemas.BusinessSettingsOut])
async def all_settings(actor: SettingsManager, db: Db) -> list[schemas.BusinessSettingsOut]:
    return await service.get_all_settings(db, actor.session.tenant_id)


@router.get("/business/settings/{category}", response_model=schemas.BusinessSettingsOut)
async def get_settings(
    category: str, actor: SettingsManager, db: Db
) -> schemas.BusinessSettingsOut:
    return await service.get_settings(db, actor.session.tenant_id, category)


@router.put("/business/settings/{category}", response_model=schemas.BusinessSettingsOut)
async def update_settings(
    category: str,
    data: schemas.BusinessSettingsUpdate,
    actor: SettingsManager,
    db: Db,
    request: Request,
) -> schemas.BusinessSettingsOut:
    return await service.update_settings(
        db, actor.session.tenant_id, actor.user.id, category, data, request_ip(request)
    )
