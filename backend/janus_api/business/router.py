# ruff: noqa: E501

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse

from janus_api.auth.service import Actor
from janus_api.business import agent_routes, automation_routes, export_jobs, schemas, service
from janus_api.business.models import BusinessExport
from janus_api.core.deps import CurrentActor, Db, request_ip, require
from janus_api.core.errors import ApiError

router = APIRouter(prefix="/v1", tags=["Business management"])
# Workflows (automations) live in their own module, included here.
router.include_router(automation_routes.router)
# AI agents: workflows whose single step is "AI decides the next step" (business/workflow_ai.py).
router.include_router(agent_routes.router)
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


def _export_out(job: BusinessExport) -> schemas.ExportOut:
    return schemas.ExportOut(
        id=str(job.id),
        status=job.status,
        file_name=job.file_name,
        file_bytes=job.file_bytes,
        rows_done=job.rows_done,
        tables_done=job.tables_done,
        tables_total=job.tables_total,
        downloads=job.downloads,
        error=job.error,
        requested_by=str(job.requested_by) if job.requested_by else None,
        created_at=job.created_at,
        finished_at=job.finished_at,
        expires_at=job.expires_at,
    )


@router.get("/business/exports", response_model=list[schemas.ExportOut])
async def list_exports(actor: Owner, db: Db) -> list[schemas.ExportOut]:
    """The business's latest exports, newest first, with how far the one being made has got."""
    export_jobs.require_owner(actor.role)
    return [_export_out(job) for job in await export_jobs.recent(db, actor.session.tenant_id)]


@router.post("/business/exports", response_model=schemas.ExportOut, status_code=202)
async def start_export(actor: Owner, db: Db, request: Request) -> schemas.ExportOut:
    """Every record of the business as spreadsheets in one ZIP, made in the background by the
    worker. Owner only; one at a time per business; audited."""
    export_jobs.require_owner(actor.role)
    job = await export_jobs.start(db, actor.session.tenant_id, actor.user.id, request_ip(request))
    return _export_out(job)


@router.get(
    "/business/exports/{export_id}/file",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/zip": {}}}},
)
async def download_export(
    export_id: int, actor: Owner, db: Db, request: Request
) -> StreamingResponse:
    """The ready ZIP, streamed. Owner only, with their own session; every download audited."""
    export_jobs.require_owner(actor.role)
    name, size, body = await export_jobs.open_download(
        db, actor.session.tenant_id, actor.user.id, export_id, request_ip(request)
    )
    # The audit row and the download count commit before the first byte goes out (Db's scope).
    return StreamingResponse(
        body,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Content-Length": str(size),
            "Cache-Control": "no-store",
        },
    )


@router.get("/business/reports/summary", response_model=schemas.ReportSummary)
async def report_summary(actor: Reports, db: Db) -> schemas.ReportSummary:
    out = await service.report_summary(db, actor.session.tenant_id)
    # Deal value hidden by the asker's CRM role: the pipeline is counted, not valued.
    if await service.deal_value_hidden(db, actor.session.tenant_id, actor.user.id):
        out = out.model_copy(update={"pipelineValue": None, "dealValueHidden": True})
    return out


@router.get("/business/structure", response_model=schemas.StructureOut)
async def structure(actor: SettingsManager, db: Db) -> schemas.StructureOut:
    """The company's departments from HR & People, with their heads and how many people each
    has, counted in the database (Business Settings → Organization Structure)."""
    return await service.structure(db, actor.session.tenant_id)
