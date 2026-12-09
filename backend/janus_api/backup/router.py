"""Business -> Backups & sandbox. Owner only: the routes need workspaces:manage (as the menu item
does) and then the Owner role, as the whole-business export does."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response
from fastapi.responses import StreamingResponse

from janus_api.auth.service import Actor
from janus_api.backup import schemas as s
from janus_api.backup import service
from janus_api.core.deps import Db, request_ip, require

router = APIRouter(prefix="/v1/business", tags=["Backups and sandbox"])
Manager = Annotated[Actor, Depends(require("workspaces:manage"))]


def _owner(actor: Actor) -> tuple[int, int]:
    service.require_owner(actor.role)
    return actor.session.tenant_id, actor.user.id


@router.get("/backups", response_model=s.BackupsOverview)
async def backups(actor: Manager, db: Db) -> s.BackupsOverview:
    tenant_id, _ = _owner(actor)
    return await service.overview(db, tenant_id)


@router.post("/backups", response_model=s.BackupOut, status_code=202)
async def start_backup(actor: Manager, db: Db, request: Request) -> s.BackupOut:
    """A full backup now, made by the worker and stored encrypted with the company's key."""
    tenant_id, user_id = _owner(actor)
    return await service.start_backup(db, tenant_id, user_id, request_ip(request))


@router.put("/backups/schedule", response_model=s.ScheduleOut)
async def set_schedule(
    data: s.ScheduleIn, actor: Manager, db: Db, request: Request
) -> s.ScheduleOut:
    tenant_id, user_id = _owner(actor)
    return await service.set_schedule(db, tenant_id, user_id, data, request_ip(request))


@router.post("/backups/{backup_id}/download-pass", response_model=s.DownloadPass)
async def download_pass(
    backup_id: int, data: s.Reauth, actor: Manager, db: Db, request: Request
) -> s.DownloadPass:
    """Password (and 2-step code) again; returns a one-time pass for the next two minutes."""
    tenant_id, user_id = _owner(actor)
    return await service.download_pass(db, tenant_id, user_id, backup_id, data, request_ip(request))


@router.get(
    "/backups/{backup_id}/file",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/zip": {}}}},
)
async def download(
    backup_id: int, ticket: str, actor: Manager, db: Db, request: Request
) -> StreamingResponse:
    """The backup's ZIP, with the Owner's own session and the one-time pass. Audited."""
    tenant_id, user_id = _owner(actor)
    name, body = await service.open_download(
        db, tenant_id, user_id, backup_id, ticket, request_ip(request)
    )
    return StreamingResponse(
        body,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@router.delete("/backups/{backup_id}", status_code=204)
async def delete_backup(backup_id: int, actor: Manager, db: Db, request: Request) -> Response:
    tenant_id, user_id = _owner(actor)
    await service.delete_backup(db, tenant_id, user_id, backup_id, request_ip(request))
    return Response(status_code=204)


@router.post("/backups/{backup_id}/restore", response_model=s.JobOut, status_code=202)
async def restore(
    backup_id: int, data: s.RestoreIn, actor: Manager, db: Db, request: Request
) -> s.JobOut:
    """Into a new company (the safe default), or over this company's records when its name is
    typed to confirm. Done by the worker."""
    tenant_id, user_id = _owner(actor)
    return await service.start_restore(db, tenant_id, user_id, backup_id, data, request_ip(request))


@router.post("/backups/copies/{company_id}/close", status_code=204)
async def close_restored_copy(
    company_id: Annotated[int, Path(gt=0, le=2**63 - 1)],
    data: s.CloseCopyIn,
    actor: Manager,
    db: Db,
    request: Request,
) -> Response:
    """Closes a company restored from a backup into a new company, once the Owner has chosen
    which of the two to keep."""
    tenant_id, user_id = _owner(actor)
    await service.close_restored_copy(db, tenant_id, user_id, company_id, data, request_ip(request))
    return Response(status_code=204)


@router.get("/backups/jobs", response_model=list[s.JobOut])
async def jobs(actor: Manager, db: Db) -> list[s.JobOut]:
    tenant_id, user_id = _owner(actor)
    return await service.recent_jobs(db, tenant_id, user_id)


@router.get("/sandbox", response_model=s.SandboxOut)
async def sandbox(actor: Manager, db: Db) -> s.SandboxOut:
    tenant_id, user_id = _owner(actor)
    return await service.sandbox_state(db, tenant_id, user_id)


@router.post("/sandbox", response_model=s.SandboxOut, status_code=202)
async def create_sandbox(
    data: s.SandboxIn, actor: Manager, db: Db, request: Request
) -> s.SandboxOut:
    tenant_id, user_id = _owner(actor)
    return await service.create_sandbox(db, tenant_id, user_id, data, request_ip(request))


@router.post("/sandbox/reset", response_model=s.SandboxOut, status_code=202)
async def reset_sandbox(
    data: s.SandboxIn, actor: Manager, db: Db, request: Request
) -> s.SandboxOut:
    tenant_id, user_id = _owner(actor)
    return await service.reset_sandbox(db, tenant_id, user_id, data, request_ip(request))


@router.delete("/sandbox", response_model=s.SandboxOut)
async def delete_sandbox(actor: Manager, db: Db, request: Request) -> s.SandboxOut:
    tenant_id, user_id = _owner(actor)
    return await service.delete_sandbox(db, tenant_id, user_id, request_ip(request))
