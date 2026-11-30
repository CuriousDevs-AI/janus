"""The worker's side of backups, restores and sandboxes ("backups" lane in worker/main.py).

- backup_once: claims a queued backup, builds the ZIP (archive.build) under the company's context
  in one read-only REPEATABLE READ transaction, encrypts it with the company's key and stores it.
  Scheduled backups past the schedule's "keep" are then deleted, oldest first.
- schedule_once: queues the scheduled backups that are due.
- data_once: claims a restore or sandbox job and does it: decrypt a backup, or copy the company
  straight into its sandbox, then restore.restore into the target company in one transaction.

Each runs beside the worker's other jobs (an asyncio task); progress is saved every few seconds
and doubles as the job's heartbeat. The Owner who asked is checked again when the work starts.
Every outcome is written to the audit log.
"""

import asyncio
import json
import logging
import re
import secrets
import tempfile
import zipfile
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.backup import archive, crypto, restore
from janus_api.backup.models import BackupSettings, CompanyBackup, DataJob
from janus_api.core import blobstore
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.org.models import Tenant
from janus_api.org.service import membership

log = logging.getLogger("janus")
MAX_ATTEMPTS = 3
PROGRESS_EVERY = 3.0
Factory = async_sessionmaker[AsyncSession]

_running: dict[str, asyncio.Task[None] | None] = {"backup": None, "data": None}


async def _owner(db: AsyncSession, user_id: int | None, tenant_id: int) -> None:
    if user_id is None:
        raise ApiError("forbidden", "The Owner who asked for this has left the company.", 403)
    try:
        _, role = await membership(db, user_id, tenant_id)
    except ApiError as error:
        raise ApiError("forbidden", "The Owner who asked for this has left.", 403) from error
    if role.name != "owner":
        raise ApiError("forbidden", "Only an Owner of the company can do this.", 403)


def _progress(
    factory: Factory, model: type[CompanyBackup] | type[DataJob], row_id: int, tenant_id: int
) -> Callable[[int, int, int], Awaitable[None]]:
    loop = asyncio.get_running_loop()
    saved = 0.0

    async def progress(done: int, total: int, rows: int) -> None:
        nonlocal saved
        if loop.time() - saved < PROGRESS_EVERY and done < total:
            return
        saved = loop.time()
        async with factory() as db, db.begin():
            await set_context(db, tenant_id=tenant_id)
            await db.execute(
                update(model)
                .where(model.id == row_id)
                .values(tables_done=done, tables_total=total, rows_done=rows, claimed_at=now())
            )

    return progress


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "company"


def _summary(manifest: dict[str, Any]) -> dict[str, Any]:
    company = manifest.get("company", {})
    return {
        "version": manifest.get("version"),
        "created_at": manifest.get("created_at"),
        "company": {"name": company.get("name"), "profile": company.get("profile", {})},
        "tables": manifest.get("tables", {}),
        "rows": manifest.get("rows", 0),
        "files": manifest.get("files", 0),
        "missing_files": manifest.get("missing_files", 0),
        "not_readable": manifest.get("not_readable", []),
    }


# --- Backups ------------------------------------------------------------------------------------


async def _fail_backup(factory: Factory, tenant_id: int, backup_id: int, message: str) -> None:
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        await db.execute(
            update(CompanyBackup)
            .where(CompanyBackup.id == backup_id, CompanyBackup.status == "running")
            .values(status="failed", error=message[:500], finished_at=now(), claimed_at=None)
        )


async def prune(db: AsyncSession, tenant_id: int, keep: int) -> list[str]:
    """Marks scheduled backups past the newest `keep` deleted; returns their files to remove."""
    old = list(
        await db.scalars(
            select(CompanyBackup)
            .where(
                CompanyBackup.tenant_id == tenant_id,
                CompanyBackup.kind == "scheduled",
                CompanyBackup.status == "ready",
            )
            .order_by(CompanyBackup.id.desc())
            .offset(keep)
        )
    )
    keys = []
    for backup in old:
        if backup.storage_key:
            keys.append(backup.storage_key)
        backup.status, backup.storage_key = "deleted", None
    return keys


async def build_backup(factory: Factory, backup_id: int, tenant_id: int, attempts: int) -> None:
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        backup = await db.get(CompanyBackup, backup_id)
        if backup is None or backup.status != "running":
            return
        user_id = backup.requested_by
        settings = await db.scalar(
            select(BackupSettings).where(BackupSettings.tenant_id == tenant_id)
        )
        wrapped = settings.wrapped_key if settings else None
        keep = settings.keep if settings else 7
        kind = backup.kind
    if attempts > MAX_ATTEMPTS:
        await _fail_backup(factory, tenant_id, backup_id, "Janus tried several times and stopped.")
        return
    if wrapped is None:
        await _fail_backup(factory, tenant_id, backup_id, "This company has no backup key yet.")
        return
    key = f"company-backups/{tenant_id}/{backup_id}-{secrets.token_hex(8)}.janusbackup"
    try:
        async with factory() as db, db.begin():
            await set_context(db, tenant_id=tenant_id, user_id=user_id)
            await _owner(db, user_id, tenant_id)
        with tempfile.TemporaryFile() as plain, tempfile.TemporaryFile() as sealed:
            async with factory() as db, db.begin():
                await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                await set_context(db, tenant_id=tenant_id, user_id=user_id)
                manifest = await archive.build(
                    db,
                    tenant_id,
                    user_id,
                    plain,
                    _progress(factory, CompanyBackup, backup_id, tenant_id),
                )
            await asyncio.to_thread(crypto.encrypt, crypto.unwrap(wrapped), plain, sealed)
            size = await blobstore.put_file(key, sealed)
    except ApiError as error:
        await _fail_backup(factory, tenant_id, backup_id, error.message)
        return
    except Exception as error:
        log.warning(
            json.dumps(
                {
                    "event": "company_backup_failed",
                    "backup_id": backup_id,
                    "tenant_id": tenant_id,
                    "exception_type": type(error).__name__,
                }
            )
        )
        await blobstore.delete(key)
        await _fail_backup(
            factory, tenant_id, backup_id, "The backup could not be made. Try again."
        )
        return
    removed: list[str] = []
    try:
        async with factory() as db, db.begin():
            await set_context(db, tenant_id=tenant_id, user_id=user_id)
            name = str(manifest["company"]["name"])
            done = await db.execute(
                update(CompanyBackup)
                .where(CompanyBackup.id == backup_id, CompanyBackup.status == "running")
                .values(
                    status="ready",
                    file_name=f"{_slug(name)}-backup-{now().date().isoformat()}.zip",
                    storage_key=key,
                    file_bytes=size,
                    rows_done=int(manifest["rows"]),
                    files_done=int(manifest["files"]),
                    manifest=_summary(manifest),
                    finished_at=now(),
                    claimed_at=None,
                    error=None,
                )
            )
            if getattr(done, "rowcount", 0) != 1:
                raise RuntimeError("The backup was taken over by another worker")
            record(
                db,
                "company.backup_made",
                tenant_id=tenant_id,
                user_id=user_id,
                details={
                    "backup_id": backup_id,
                    "kind": kind,
                    "rows": int(manifest["rows"]),
                    "bytes": size,
                },
            )
            if kind == "scheduled":
                removed = await prune(db, tenant_id, keep)
    except Exception:
        await blobstore.delete(key)
        raise
    for old in removed:
        await blobstore.delete(old)


# --- Restores and sandboxes ---------------------------------------------------------------------


async def _fail_job(factory: Factory, tenant_id: int, job_id: int, message: str) -> None:
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        await db.execute(
            update(DataJob)
            .where(DataJob.id == job_id, DataJob.status == "running")
            .values(status="failed", error=message[:500], finished_at=now(), claimed_at=None)
        )
        job = await db.get(DataJob, job_id)
        if job is not None:
            await set_context(db, tenant_id=tenant_id, user_id=job.requested_by)
            record(
                db,
                f"company.{job.kind}_failed",
                tenant_id=tenant_id,
                user_id=job.requested_by,
                details={"job_id": job_id, "target_tenant_id": job.target_tenant_id},
            )


async def _fetch_backup(factory: Factory, job: DataJob, target: Any) -> None:
    """The job's backup, decrypted into `target`."""
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=job.tenant_id)
        backup = await db.get(CompanyBackup, job.backup_id) if job.backup_id else None
        settings = await db.scalar(
            select(BackupSettings).where(BackupSettings.tenant_id == job.tenant_id)
        )
        if backup is None or backup.status != "ready" or not backup.storage_key:
            raise ApiError("backup_missing", "That backup is no longer available.", 404)
        if settings is None:
            raise ApiError("backup_key_missing", "This company's backup key is missing.", 500)
        storage_key, wrapped = backup.storage_key, settings.wrapped_key
    with tempfile.TemporaryFile() as sealed:
        async for piece in blobstore.chunks(storage_key):
            await asyncio.to_thread(sealed.write, piece)
        await asyncio.to_thread(crypto.decrypt, crypto.unwrap(wrapped), sealed, target)


async def _copy_company(factory: Factory, job: DataJob, target: Any) -> None:
    """The source company's records straight into a ZIP (never stored), for its sandbox."""
    async with factory() as db, db.begin():
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await set_context(db, tenant_id=job.tenant_id, user_id=job.requested_by)
        await archive.build(
            db,
            job.tenant_id,
            job.requested_by,
            target,
            _progress(factory, DataJob, job.id, job.tenant_id),
            sample=job.sample,
        )


async def run_job(factory: Factory, job_id: int, tenant_id: int, attempts: int) -> None:
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        job = await db.get(DataJob, job_id)
        if job is None or job.status != "running":
            return
        db.expunge(job)
    if attempts > MAX_ATTEMPTS:
        await _fail_job(factory, tenant_id, job_id, "Janus tried several times and stopped.")
        return
    outcome = restore.Outcome()
    try:
        async with factory() as db, db.begin():
            await set_context(db, tenant_id=tenant_id, user_id=job.requested_by)
            await _owner(db, job.requested_by, tenant_id)
        with tempfile.TemporaryFile() as plain:
            if job.kind in ("restore_new", "restore_replace"):
                await _fetch_backup(factory, job, plain)
            elif job.kind in ("sandbox_copy", "sandbox_reset"):
                await _copy_company(factory, job, plain)
            async with factory() as db, db.begin():
                await set_context(db, tenant_id=job.target_tenant_id, user_id=job.requested_by)
                progress = _progress(factory, DataJob, job.id, job.target_tenant_id)
                if job.kind == "sandbox_delete":
                    await restore.clear_company(db, job.target_tenant_id, outcome)
                else:
                    plain.seek(0)
                    with zipfile.ZipFile(plain) as source:
                        await restore.restore(
                            db,
                            source,
                            job.target_tenant_id,
                            sample=job.sample,
                            progress=progress,
                            outcome=outcome,
                        )
    except ApiError as error:
        await restore.remove_files(outcome.new_file_keys)
        await _fail_job(factory, tenant_id, job_id, error.message)
        return
    except Exception as error:
        log.warning(
            json.dumps(
                {
                    "event": "company_data_job_failed",
                    "job_id": job_id,
                    "kind": job.kind,
                    "exception_type": type(error).__name__,
                    "detail": str(error)[:300],
                }
            )
        )
        await restore.remove_files(outcome.new_file_keys)
        await _fail_job(
            factory, tenant_id, job_id, "It could not be finished; nothing was changed. Try again."
        )
        return
    result = outcome.as_dict()
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id, user_id=job.requested_by)
        await db.execute(
            update(DataJob)
            .where(DataJob.id == job_id)
            .values(status="done", result=result, finished_at=now(), claimed_at=None, error=None)
        )
        details = {
            "job_id": job_id,
            "target_tenant_id": job.target_tenant_id,
            "rows": int(result["rows_restored"]),
            "left_out": int(result["rows_left_out"]),
        }
        record(
            db,
            f"company.{job.kind}_done",
            tenant_id=tenant_id,
            user_id=job.requested_by,
            details=details,
        )
        if job.target_tenant_id != tenant_id:
            await set_context(db, tenant_id=job.target_tenant_id, user_id=job.requested_by)
            target = await db.get(Tenant, job.target_tenant_id)
            if target is not None:
                record(
                    db,
                    f"company.{job.kind}_done",
                    tenant_id=job.target_tenant_id,
                    user_id=job.requested_by,
                    details={**details, "from_tenant_id": tenant_id},
                )
    # The files of the records that were replaced (only copies Janus made on an earlier restore).
    await restore.remove_files(outcome.old_file_keys)


# --- Claiming -----------------------------------------------------------------------------------


def _done(name: str) -> Callable[[asyncio.Task[None]], None]:
    def finished(task: asyncio.Task[None]) -> None:
        if not task.cancelled() and task.exception() is not None:
            log.error(
                json.dumps(
                    {
                        "event": "worker_transaction_failed",
                        "job": name,
                        "exception_type": type(task.exception()).__name__,
                    }
                )
            )

    return finished


async def backup_once(factory: Factory, *, wait: bool = False) -> bool:
    running = _running["backup"]
    if running is not None and not running.done():
        return False
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_company_backup()"))).first()
    if claim is None:
        return False
    work = build_backup(factory, int(claim.id), int(claim.tenant_id), int(claim.attempts))
    if wait:
        await work
        return True
    task = asyncio.create_task(work)
    task.add_done_callback(_done("company_backup"))
    _running["backup"] = task
    return True


async def data_once(factory: Factory, *, wait: bool = False) -> bool:
    running = _running["data"]
    if running is not None and not running.done():
        return False
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_company_data_job()"))).first()
    if claim is None:
        return False
    work = run_job(factory, int(claim.id), int(claim.tenant_id), int(claim.attempts))
    if wait:
        await work
        return True
    task = asyncio.create_task(work)
    task.add_done_callback(_done("company_data_job"))
    _running["data"] = task
    return True


async def schedule_once(factory: Factory) -> bool:
    async with factory() as db, db.begin():
        queued = await db.scalar(text("SELECT public.queue_due_company_backups()"))
    return bool(queued)
