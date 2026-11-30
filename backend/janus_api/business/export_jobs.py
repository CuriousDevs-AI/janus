"""The Owner's export as a background job: asked for in the API, built in the worker.

- start(): the Owner asks; a queued row (one queued or running per company at a time).
- The worker's "exports" lane claims it, builds the ZIP with export.build into a temporary file,
  a chunk of rows at a time, and stores it in the file store CRM attachments and imports use.
  The build runs beside the worker's other jobs (an asyncio task), so a big company never holds
  up anything else; its progress is saved every few seconds and doubles as its heartbeat.
- The Owner downloads it through an authenticated endpoint (their session; nothing secret in the
  URL), for 7 days. Asking, building and every download are in the audit log.
- expire_once(): files past their 7 days are deleted and the export marked expired.
"""

import asyncio
import json
import logging
import secrets
import tempfile
from collections.abc import AsyncIterator
from datetime import timedelta

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.business import export
from janus_api.business.models import BusinessExport
from janus_api.core import blobstore
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import current_tenant, set_context

log = logging.getLogger("janus")
KEEP_FOR = timedelta(days=7)
MAX_ATTEMPTS = 3
# Progress is written at most this often (seconds); it also tells a second worker this one lives.
PROGRESS_EVERY = 3.0
ACTIVE = ("queued", "running")
BUSY = "An export is already being made. Wait for it to finish, then download it."
OWNER_ONLY = "Only the business's Owner can export all of its records."

# The build this worker process is running, if any (one at a time per process).
_running: asyncio.Task[None] | None = None


def require_owner(role: str) -> None:
    if role != "owner":
        raise ApiError("forbidden", OWNER_ONLY, 403)


async def start(db: AsyncSession, tenant_id: int, user_id: int, ip: str) -> BusinessExport:
    active = await db.scalar(
        select(BusinessExport.id).where(
            BusinessExport.tenant_id == current_tenant(),
            BusinessExport.tenant_id == tenant_id,
            BusinessExport.status.in_(ACTIVE),
        )
    )
    if active is not None:
        raise ApiError("export_running", BUSY, 409)
    job = BusinessExport(tenant_id=tenant_id, requested_by=user_id, status="queued")
    try:
        async with db.begin_nested():
            db.add(job)
            await db.flush()
    except IntegrityError:
        # Two clicks at once: the partial unique index lets only one through.
        raise ApiError("export_running", BUSY, 409) from None
    record(
        db,
        "business.export_requested",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"export_id": job.id},
    )
    await db.refresh(job)
    return job


async def recent(db: AsyncSession, tenant_id: int) -> list[BusinessExport]:
    return list(
        await db.scalars(
            select(BusinessExport)
            .where(
                BusinessExport.tenant_id == current_tenant(), BusinessExport.tenant_id == tenant_id
            )
            .order_by(BusinessExport.id.desc())
            .limit(5)
        )
    )


async def open_download(
    db: AsyncSession, tenant_id: int, user_id: int, export_id: int, ip: str
) -> tuple[str, int, AsyncIterator[bytes]]:
    """The ready file's name, size and bytes (streamed), with the download audited."""
    job = await db.scalar(
        select(BusinessExport).where(
            BusinessExport.tenant_id == current_tenant(),
            BusinessExport.tenant_id == tenant_id,
            BusinessExport.id == export_id,
        )
    )
    if job is None:
        raise ApiError("not_found", "Export not found.", 404)
    if job.status == "expired" or (job.expires_at is not None and job.expires_at <= now()):
        raise ApiError("export_expired", "This export has expired. Start a new one.", 410)
    if job.status != "ready" or not job.storage_key:
        raise ApiError("export_not_ready", "This export is not ready yet.", 409)
    job.downloads += 1
    record(
        db,
        "business.export_downloaded",
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        details={"export_id": job.id, "bytes": job.file_bytes},
    )
    return job.file_name, job.file_bytes, blobstore.chunks(job.storage_key)


async def _finish_failed(
    factory: async_sessionmaker[AsyncSession], tenant_id: int, export_id: int, message: str
) -> None:
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        await db.execute(
            update(BusinessExport)
            .where(BusinessExport.id == export_id, BusinessExport.status == "running")
            .values(status="failed", error=message[:500], finished_at=now(), claimed_at=None)
        )


async def _build(
    factory: async_sessionmaker[AsyncSession], export_id: int, tenant_id: int, attempts: int
) -> None:
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        job = await db.get(BusinessExport, export_id)
        if job is None or job.status != "running":
            return
        user_id = job.requested_by
    if attempts > MAX_ATTEMPTS:
        await _finish_failed(
            factory, tenant_id, export_id, "Janus tried several times and could not finish it."
        )
        return
    if user_id is None:
        await _finish_failed(factory, tenant_id, export_id, "The Owner who asked has left.")
        return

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
                update(BusinessExport)
                .where(BusinessExport.id == export_id)
                .values(tables_done=done, tables_total=total, rows_done=rows, claimed_at=now())
            )

    key = f"business-exports/{tenant_id}/{export_id}-{secrets.token_hex(8)}.zip"
    try:
        with tempfile.TemporaryFile(suffix=".zip") as target:
            async with factory() as db, db.begin():
                await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                await set_context(db, tenant_id=tenant_id, user_id=user_id)
                built = await export.build(db, tenant_id, user_id, target, progress)
            size = await blobstore.put_file(key, target)
    except ApiError as error:
        await _finish_failed(factory, tenant_id, export_id, error.message)
        return
    except Exception as error:
        log.warning(
            json.dumps(
                {
                    "event": "business_export_failed",
                    "export_id": export_id,
                    "tenant_id": tenant_id,
                    "exception_type": type(error).__name__,
                }
            )
        )
        await blobstore.delete(key)
        await _finish_failed(
            factory, tenant_id, export_id, "The export could not be made. Start it again."
        )
        return
    try:
        async with factory() as db, db.begin():
            # The audit row names the Owner who asked (the audit log checks it is them).
            await set_context(db, tenant_id=tenant_id, user_id=user_id)
            done = await db.execute(
                update(BusinessExport)
                .where(BusinessExport.id == export_id, BusinessExport.status == "running")
                .values(
                    status="ready",
                    file_name=built.name,
                    storage_key=key,
                    file_bytes=size,
                    rows_done=built.rows,
                    finished_at=now(),
                    expires_at=now() + KEEP_FOR,
                    claimed_at=None,
                    error=None,
                )
            )
            if getattr(done, "rowcount", 0) != 1:
                raise RuntimeError("The export was taken over by another worker")
            record(
                db,
                "business.exported",
                tenant_id=tenant_id,
                user_id=user_id,
                details={"export_id": export_id, "rows": built.rows, "bytes": size},
            )
    except Exception:
        await blobstore.delete(key)
        raise


def _done(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.error(
            json.dumps(
                {
                    "event": "worker_transaction_failed",
                    "job": "business_export",
                    "exception_type": type(task.exception()).__name__,
                }
            )
        )


async def run_once(factory: async_sessionmaker[AsyncSession], *, wait: bool = False) -> bool:
    """Claims the next export and starts building it beside the worker's other jobs (or, with
    wait=True, builds it before returning). Returns True when it started one."""
    global _running
    if _running is not None and not _running.done():
        return False
    _running = None
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_business_export()"))).first()
    if claim is None:
        return False
    work = _build(factory, int(claim.id), int(claim.tenant_id), int(claim.attempts))
    if wait:
        await work
        return True
    _running = asyncio.create_task(work)
    _running.add_done_callback(_done)
    return True


async def expire_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Deletes the files of exports past their 7 days and marks them expired. The rows stay, so
    the page and the audit trail still say an export was made."""
    async with factory() as db, db.begin():
        rows = (await db.execute(text("SELECT * FROM public.expire_business_exports()"))).all()
        # A file that cannot be deleted rolls the batch back; the next pass tries again.
        for row in rows:
            if row.storage_key:
                await blobstore.delete(str(row.storage_key))
    return bool(rows)
