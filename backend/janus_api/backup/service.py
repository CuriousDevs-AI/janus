"""Backups, restores and the sandbox, as the Owner uses them (the worker does the work: jobs.py).

Everything here is for the company's Owner only, and every change is written to the audit log.
"""

import asyncio
import secrets
import tempfile
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import reauthenticate
from janus_api.backup import crypto, plan
from janus_api.backup import schemas as s
from janus_api.backup.archive import PROFILE
from janus_api.backup.models import BackupSettings, CompanyBackup, DataJob, Sandbox
from janus_api.backup.sandbox import is_restored_copy as is_restored_copy
from janus_api.backup.sandbox import is_sandbox as is_sandbox
from janus_api.billing import service as billing
from janus_api.core import blobstore
from janus_api.core.errors import ApiError
from janus_api.core.security import digest, now
from janus_api.core.tenancy import current_tenant, set_context
from janus_api.org import overview as org_overview
from janus_api.org import service as org
from janus_api.org.models import Membership, Role, Tenant

OWNER_ONLY = "Only the company's Owner can manage backups and the sandbox."
BUSY = "A backup is already being made. Wait for it to finish."
JOB_BUSY = "That company is already being restored or copied. Wait for it to finish."
TICKET_FOR = timedelta(minutes=2)
EVERY = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
MAX_COMPANIES = 20


def require_owner(role: str) -> None:
    if role != "owner":
        raise ApiError("forbidden", OWNER_ONLY, 403)


async def _settings(db: AsyncSession, tenant_id: int, user_id: int) -> BackupSettings:
    """The company's backup settings, made (with its own new key) the first time."""
    found = await db.scalar(
        select(BackupSettings).where(
            BackupSettings.tenant_id == current_tenant(), BackupSettings.tenant_id == tenant_id
        )
    )
    if found is not None:
        return found
    made = BackupSettings(
        tenant_id=tenant_id,
        frequency="off",
        keep=7,
        wrapped_key=crypto.new_wrapped_key(),
        updated_by=user_id,
    )
    try:
        async with db.begin_nested():
            db.add(made)
            await db.flush()
    except IntegrityError:
        found = await db.scalar(select(BackupSettings).where(BackupSettings.tenant_id == tenant_id))
        assert found is not None
        return found
    return made


def backup_out(backup: CompanyBackup, names: dict[int, str]) -> s.BackupOut:
    tables = backup.manifest.get("tables") if isinstance(backup.manifest, dict) else None
    return s.BackupOut(
        id=str(backup.id),
        kind=backup.kind,  # type: ignore[arg-type]
        status=backup.status,  # type: ignore[arg-type]
        fileName=backup.file_name,
        fileBytes=backup.file_bytes,
        rows=backup.rows_done,
        files=backup.files_done,
        tablesDone=backup.tables_done,
        tablesTotal=backup.tables_total,
        downloads=backup.downloads,
        error=backup.error,
        requestedBy=names.get(backup.requested_by) if backup.requested_by else None,
        createdAt=backup.created_at,
        finishedAt=backup.finished_at,
        tables=tables if isinstance(tables, dict) else {},
    )


async def _names(db: AsyncSession, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = (await db.execute(select(User.id, User.name).where(User.id.in_(list(ids))))).all()
    return {int(row[0]): str(row[1]) for row in rows}


async def overview(db: AsyncSession, tenant_id: int) -> s.BackupsOverview:
    backups = list(
        await db.scalars(
            select(CompanyBackup)
            .where(
                CompanyBackup.tenant_id == current_tenant(),
                CompanyBackup.tenant_id == tenant_id,
                CompanyBackup.status != "deleted",
            )
            .order_by(CompanyBackup.id.desc())
            .limit(30)
        )
    )
    names = await _names(db, {b.requested_by for b in backups if b.requested_by})
    settings = await db.scalar(select(BackupSettings).where(BackupSettings.tenant_id == tenant_id))
    return s.BackupsOverview(
        backups=[backup_out(b, names) for b in backups],
        schedule=s.ScheduleOut(
            frequency=settings.frequency if settings else "off",  # type: ignore[arg-type]
            keep=settings.keep if settings else 7,
            nextRunAt=settings.next_run_at if settings else None,
        ),
        leftOut=[s.LeftOut.model_validate(item) for item in plan.left_out()],
        included=[table.name for table in plan.tables()],
        isSandbox=await is_sandbox(db, tenant_id),
    )


async def start_backup(db: AsyncSession, tenant_id: int, user_id: int, ip: str) -> s.BackupOut:
    await _settings(db, tenant_id, user_id)
    backup = CompanyBackup(tenant_id=tenant_id, kind="manual", requested_by=user_id)
    try:
        async with db.begin_nested():
            db.add(backup)
            await db.flush()
    except IntegrityError:
        raise ApiError("backup_running", BUSY, 409) from None
    record(
        db,
        "company.backup_requested",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"backup_id": backup.id},
    )
    await db.refresh(backup)
    return backup_out(backup, await _names(db, {user_id}))


async def set_schedule(
    db: AsyncSession, tenant_id: int, user_id: int, data: s.ScheduleIn, ip: str
) -> s.ScheduleOut:
    settings = await _settings(db, tenant_id, user_id)
    before = settings.frequency
    settings.frequency, settings.keep, settings.updated_by = data.frequency, data.keep, user_id
    if data.frequency == "off":
        settings.next_run_at = None
    elif before != data.frequency or settings.next_run_at is None:
        # The first scheduled backup runs within the hour; then daily or weekly from then.
        settings.next_run_at = now() + timedelta(minutes=5)
    record(
        db,
        "company.backup_schedule_changed",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"frequency": data.frequency, "keep": data.keep, "was": before},
    )
    await db.flush()
    return s.ScheduleOut(
        frequency=settings.frequency,  # type: ignore[arg-type]
        keep=settings.keep,
        nextRunAt=settings.next_run_at,
    )


async def _backup(db: AsyncSession, tenant_id: int, backup_id: int) -> CompanyBackup:
    backup = await db.scalar(
        select(CompanyBackup).where(
            CompanyBackup.tenant_id == current_tenant(),
            CompanyBackup.tenant_id == tenant_id,
            CompanyBackup.id == backup_id,
        )
    )
    if backup is None or backup.status == "deleted":
        raise ApiError("not_found", "Backup not found.", 404)
    return backup


async def download_pass(
    db: AsyncSession, tenant_id: int, user_id: int, backup_id: int, data: s.Reauth, ip: str
) -> s.DownloadPass:
    backup = await _backup(db, tenant_id, backup_id)
    if backup.status != "ready":
        raise ApiError("backup_not_ready", "This backup is not ready.", 409)
    await reauthenticate(db, user_id, tenant_id, data.password, data.code, ip, "backup_download")
    ticket = secrets.token_urlsafe(24)
    backup.ticket_hash, backup.ticket_expires_at = digest(ticket), now() + TICKET_FOR
    return s.DownloadPass(ticket=ticket, expiresAt=backup.ticket_expires_at)


async def open_download(
    db: AsyncSession, tenant_id: int, user_id: int, backup_id: int, ticket: str, ip: str
) -> tuple[str, AsyncIterator[bytes]]:
    """The backup as its ZIP (decrypted as it streams), once, with the pass just issued."""
    backup = await _backup(db, tenant_id, backup_id)
    fresh = backup.ticket_expires_at is not None and backup.ticket_expires_at > now()
    if not ticket or backup.ticket_hash != digest(ticket) or not fresh:
        raise ApiError("reauth_required", "Confirm your password again to download.", 403)
    if backup.status != "ready" or not backup.storage_key:
        raise ApiError("backup_not_ready", "This backup is not ready.", 409)
    settings = await db.scalar(select(BackupSettings).where(BackupSettings.tenant_id == tenant_id))
    if settings is None:
        raise ApiError("backup_key_missing", "This company's backup key is missing.", 500)
    backup.ticket_hash, backup.ticket_expires_at = None, None
    backup.downloads += 1
    record(
        db,
        "company.backup_downloaded",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"backup_id": backup.id, "bytes": backup.file_bytes},
    )
    return backup.file_name, _plain(backup.storage_key, crypto.unwrap(settings.wrapped_key))


async def _plain(storage_key: str, key: bytes) -> AsyncIterator[bytes]:
    with tempfile.TemporaryFile() as sealed:
        async for piece in blobstore.chunks(storage_key):
            await asyncio.to_thread(sealed.write, piece)
        pieces = crypto.pieces(key, sealed)
        while True:
            piece = await asyncio.to_thread(next, pieces, None)
            if piece is None:
                return
            yield piece


async def delete_backup(
    db: AsyncSession, tenant_id: int, user_id: int, backup_id: int, ip: str
) -> None:
    backup = await _backup(db, tenant_id, backup_id)
    if backup.status in ("queued", "running"):
        raise ApiError("backup_running", "Wait for this backup to finish first.", 409)
    key = backup.storage_key
    backup.status, backup.storage_key = "deleted", None
    record(
        db,
        "company.backup_deleted",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"backup_id": backup_id},
    )
    await db.flush()
    if key:
        await blobstore.delete(key)


# --- Restore and sandbox ------------------------------------------------------------------------


async def _new_company(
    db: AsyncSession, user_id: int, current: int, name: str, profile: dict[str, Any], *, count: bool
) -> int:
    """A new company with this Owner as its Owner, starting with the given profile. Leaves the
    context on the new company."""
    owned = await org_overview.owned_tenants(db, user_id)
    if count:
        await billing.check_room(db, current, company=True)
    if len(owned) >= MAX_COMPANIES:
        raise ApiError("company_limit", f"One login can own up to {MAX_COMPANIES} companies.", 409)
    tenant_id = await org.create_workspace(db, user_id, name[:160])
    tenant = await db.get(Tenant, tenant_id)
    assert tenant is not None
    for field in PROFILE:
        if field in profile and profile[field] is not None:
            setattr(tenant, field, profile[field])
    await db.flush()
    return tenant_id


async def _queue(db: AsyncSession, job: DataJob) -> DataJob:
    try:
        async with db.begin_nested():
            db.add(job)
            await db.flush()
    except IntegrityError:
        raise ApiError("job_running", JOB_BUSY, 409) from None
    return job


async def start_restore(
    db: AsyncSession, tenant_id: int, user_id: int, backup_id: int, data: s.RestoreIn, ip: str
) -> s.JobOut:
    backup = await _backup(db, tenant_id, backup_id)
    if backup.status != "ready":
        raise ApiError("backup_not_ready", "Only a finished backup can be restored.", 409)
    if backup.format_version > plan.VERSION:
        raise ApiError("backup_version", "This backup was made by a newer Janus.", 422)
    tenant = await db.get(Tenant, tenant_id)
    assert tenant is not None
    if data.mode == "replace":
        if data.confirmName.strip() != tenant.name.strip():
            raise ApiError(
                "confirm_name",
                "Type the company's name exactly as shown to replace its records.",
                400,
            )
        if not data.password:
            raise ApiError(
                "reauth_required", "Confirm your password to replace this company's records.", 403
            )
        await reauthenticate(db, user_id, tenant_id, data.password, data.code, ip, "backup_restore")
        target = tenant_id
        kind = "restore_replace"
    else:
        company = backup.manifest.get("company", {}) if isinstance(backup.manifest, dict) else {}
        profile = company.get("profile", {}) if isinstance(company, dict) else {}
        stamp = (backup.finished_at or backup.created_at).strftime("%d %b %Y")
        try:
            target = await _new_company(
                db, user_id, tenant_id, f"{tenant.name} (restored {stamp})", profile, count=True
            )
        finally:
            await set_context(db, tenant_id=tenant_id, user_id=user_id)
        kind = "restore_new"
    job = await _queue(
        db,
        DataJob(
            tenant_id=tenant_id,
            kind=kind,
            target_tenant_id=target,
            backup_id=backup.id,
            requested_by=user_id,
        ),
    )
    record(
        db,
        "company.restore_requested",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"backup_id": backup.id, "mode": data.mode, "target_tenant_id": target},
    )
    return (await _jobs_out(db, [job], user_id, tenant_id))[0]


async def close_restored_copy(
    db: AsyncSession, tenant_id: int, user_id: int, copy_id: int, data: s.CloseCopyIn, ip: str
) -> None:
    """Closes a company made by restoring a backup into a new company, from it or from the
    company it was restored from: nobody can open it any more, it leaves the Portfolio, the plan
    and the company switcher, and its scheduled reports stop (they go only to active members).
    Its records stay as they are. Only a restored copy can be closed this way."""
    job = await db.scalar(
        select(DataJob)
        .where(
            DataJob.kind == "restore_new",
            DataJob.target_tenant_id == copy_id,
            or_(DataJob.tenant_id == tenant_id, DataJob.target_tenant_id == tenant_id),
        )
        .order_by(DataJob.id.desc())
        .limit(1)
    )
    if job is None:
        raise ApiError("not_found", "That restored company was not found.", 404)
    if job.status in ("queued", "running"):
        raise ApiError("job_running", "Wait for the restore to finish first.", 409)
    await set_context(db, tenant_id=copy_id, user_id=user_id)
    try:
        require_owner((await org.membership(db, user_id, copy_id))[1].name)
        copy = await db.get(Tenant, copy_id)
        assert copy is not None
        if data.confirmName.strip() != copy.name.strip():
            raise ApiError(
                "confirm_name",
                "Type the restored company's name exactly as shown to close it.",
                400,
            )
        _, invites = await org.seat_holders(db, copy_id)
        await org.withdraw_invitations(db, copy_id, [i_id for i_id, _ in invites])
        await db.execute(
            update(Membership)
            .where(Membership.tenant_id == copy_id, Membership.status != "disabled")
            .values(status="disabled")
        )
        record(
            db,
            "company.restored_copy_closed",
            tenant_id=copy_id,
            user_id=user_id,
            ip=ip,
            details={"from_tenant_id": job.tenant_id},
        )
    finally:
        await set_context(db, tenant_id=tenant_id, user_id=user_id)
    if tenant_id != copy_id:
        record(
            db,
            "company.restored_copy_closed",
            tenant_id=tenant_id,
            user_id=user_id,
            ip=ip,
            details={"copy_tenant_id": copy_id},
        )


async def _jobs_out(
    db: AsyncSession, jobs: list[DataJob], user_id: int, current: int
) -> list[s.JobOut]:
    out = []
    for job in jobs:
        await db.refresh(job)
    names: dict[int, str] = {}
    owned = set(await org_overview.owned_tenants(db, user_id))
    for job in jobs:
        if job.target_tenant_id not in names:
            names[job.target_tenant_id] = await _company_name(
                db, job.target_tenant_id, user_id, current
            )
    for job in jobs:
        out.append(
            s.JobOut(
                id=str(job.id),
                kind=job.kind,
                status=job.status,  # type: ignore[arg-type]
                targetCompanyId=str(job.target_tenant_id),
                targetCompanyName=names.get(job.target_tenant_id, ""),
                backupId=str(job.backup_id) if job.backup_id else None,
                sample=job.sample,
                rowsDone=job.rows_done,
                tablesDone=job.tables_done,
                tablesTotal=job.tables_total,
                result=job.result or {},
                error=job.error,
                createdAt=job.created_at,
                finishedAt=job.finished_at,
                closable=job.kind == "restore_new"
                and job.status in ("done", "failed")
                and job.target_tenant_id != current
                and job.target_tenant_id in owned,
            )
        )
    return out


async def recent_jobs(db: AsyncSession, tenant_id: int, user_id: int) -> list[s.JobOut]:
    jobs = list(
        await db.scalars(
            select(DataJob)
            .where(or_(DataJob.tenant_id == tenant_id, DataJob.target_tenant_id == tenant_id))
            .order_by(DataJob.id.desc())
            .limit(10)
        )
    )
    return await _jobs_out(db, jobs, user_id, tenant_id)


async def _active_sandbox(db: AsyncSession, source_id: int) -> Sandbox | None:
    return await db.scalar(
        select(Sandbox).where(Sandbox.source_tenant_id == source_id, Sandbox.status == "active")
    )


async def sandbox_state(db: AsyncSession, tenant_id: int, user_id: int) -> s.SandboxOut:
    mine = await db.scalar(select(Sandbox).where(Sandbox.tenant_id == tenant_id))
    if mine is not None:
        source = await _company_name(db, mine.source_tenant_id, user_id, tenant_id)
        return s.SandboxOut(
            isSandbox=True,
            sandbox=None,
            source={"id": str(mine.source_tenant_id), "name": source},
            jobs=await recent_jobs(db, tenant_id, user_id),
        )
    box = await _active_sandbox(db, tenant_id)
    sandbox = None
    if box is not None:
        sandbox = {
            "id": str(box.tenant_id),
            "name": await _company_name(db, box.tenant_id, user_id, tenant_id),
            "copy": box.copy_mode,
            "createdAt": box.created_at.isoformat(),
            "resetAt": box.reset_at.isoformat() if box.reset_at else None,
        }
    return s.SandboxOut(
        isSandbox=False,
        sandbox=sandbox,
        source=None,
        jobs=await recent_jobs(db, tenant_id, user_id),
    )


async def _company_name(db: AsyncSession, other: int, user_id: int, current: int) -> str:
    """Another company's name (the tenants table only shows the current company's row)."""
    await set_context(db, tenant_id=other, user_id=user_id)
    try:
        return str(await db.scalar(select(Tenant.name).where(Tenant.id == other)) or "")
    finally:
        await set_context(db, tenant_id=current, user_id=user_id)


async def create_sandbox(
    db: AsyncSession, tenant_id: int, user_id: int, data: s.SandboxIn, ip: str
) -> s.SandboxOut:
    if await is_sandbox(db, tenant_id):
        raise ApiError("sandbox_in_sandbox", "A sandbox cannot have its own sandbox.", 409)
    if await _active_sandbox(db, tenant_id) is not None:
        raise ApiError("sandbox_exists", "This company already has a sandbox.", 409)
    tenant = await db.get(Tenant, tenant_id)
    assert tenant is not None
    profile = {field: getattr(tenant, field) for field in PROFILE}
    owners = list(
        await db.scalars(
            select(Membership.user_id)
            .join(Role, Role.id == Membership.role_id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.status == "active",
                Role.tenant_id.is_(None),
                Role.name == "owner",
                Membership.user_id != user_id,
            )
        )
    )
    try:
        target = await _new_company(
            db, user_id, tenant_id, f"{tenant.name} (Sandbox)", profile, count=False
        )
        owner_role = await org.system_role(db, "owner")
        for other in owners:
            db.add(Membership(tenant_id=target, user_id=other, role_id=owner_role.id))
        db.add(
            Sandbox(
                tenant_id=target,
                source_tenant_id=tenant_id,
                copy_mode=data.records,
                created_by=user_id,
            )
        )
        await db.flush()
        record(
            db,
            "company.sandbox_created",
            tenant_id=target,
            user_id=user_id,
            ip=ip,
            details={"from_tenant_id": tenant_id, "copy": data.records},
        )
    finally:
        await set_context(db, tenant_id=tenant_id, user_id=user_id)
    await _queue(
        db,
        DataJob(
            tenant_id=tenant_id,
            kind="sandbox_copy",
            target_tenant_id=target,
            sample=data.records == "sample",
            requested_by=user_id,
        ),
    )
    record(
        db,
        "company.sandbox_created",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"sandbox_tenant_id": target, "copy": data.records},
    )
    return await sandbox_state(db, tenant_id, user_id)


async def _own_sandbox(db: AsyncSession, tenant_id: int) -> Sandbox:
    box = await _active_sandbox(db, tenant_id)
    if box is None:
        raise ApiError("not_found", "This company has no sandbox.", 404)
    return box


async def reset_sandbox(
    db: AsyncSession, tenant_id: int, user_id: int, data: s.SandboxIn, ip: str
) -> s.SandboxOut:
    box = await _own_sandbox(db, tenant_id)
    await _queue(
        db,
        DataJob(
            tenant_id=tenant_id,
            kind="sandbox_reset",
            target_tenant_id=box.tenant_id,
            sample=data.records == "sample",
            requested_by=user_id,
        ),
    )
    box.copy_mode, box.reset_at = data.records, now()
    record(
        db,
        "company.sandbox_reset",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"sandbox_tenant_id": box.tenant_id, "copy": data.records},
    )
    return await sandbox_state(db, tenant_id, user_id)


async def delete_sandbox(db: AsyncSession, tenant_id: int, user_id: int, ip: str) -> s.SandboxOut:
    box = await _own_sandbox(db, tenant_id)
    target = box.tenant_id
    await _queue(
        db,
        DataJob(
            tenant_id=tenant_id,
            kind="sandbox_delete",
            target_tenant_id=target,
            requested_by=user_id,
        ),
    )
    box.status, box.deleted_at = "deleted", now()
    await db.flush()
    # Nobody can open it any more; the worker then clears its records.
    await set_context(db, tenant_id=target, user_id=user_id)
    try:
        await db.execute(
            update(Membership)
            .where(Membership.tenant_id == target, Membership.status == "active")
            .values(status="archived")
        )
        record(
            db,
            "company.sandbox_deleted",
            tenant_id=target,
            user_id=user_id,
            ip=ip,
            details={"from_tenant_id": tenant_id},
        )
    finally:
        await set_context(db, tenant_id=tenant_id, user_id=user_id)
    record(
        db,
        "company.sandbox_deleted",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"sandbox_tenant_id": target},
    )
    return await sandbox_state(db, tenant_id, user_id)
