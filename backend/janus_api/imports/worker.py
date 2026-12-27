"""The worker's "imports" lane: one bounded step of one import at a time.

- analysing: read the uploaded file into staged chunks and guess the column mapping.
- fetching: one piece of a pull from Zoho CRM, HubSpot or LeadSquared (a page or a job poll),
  then wait (a Zoho export is polled every 15 seconds, a rate limit waits it out).
- previewing: the dry run over every row; counts, owners and stages to map, the row report.
- importing: chunks of rows, each chunk in its own transaction with the cursor, so a restart
  goes on where it stopped and never writes a row twice.
- undoing: batches of deletes, newest records first.

Run this lane in its own worker process for big imports (JANUS_WORKER_LANES=imports), so a
200,000-row file never delays WhatsApp sends or reminders.
"""

import json
import logging
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from janus_api.audit.service import record
from janus_api.core import blobstore
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.imports import engine, fields, reader, undo
from janus_api.imports.models import DataImport, DataImportIssue, DataImportTemplate
from janus_api.imports.providers import hubspot, leadsquared, zoho
from janus_api.imports.providers.base import Pull
from janus_api.imports.providers.http import ProviderError
from janus_api.plugins.models import PluginConnection

log = logging.getLogger("janus")
MAX_ATTEMPTS = 5
STEP_SECONDS = 8.0
PROVIDERS = {"zoho_crm": zoho, "hubspot": hubspot, "leadsquared": leadsquared}


def _fail(imp: DataImport, message: str) -> None:
    imp.status = "failed"
    imp.error = message[:500]
    imp.finished_at = now()


async def _saved_mapping(db: AsyncSession, imp: DataImport, obj: str) -> dict[str, str]:
    row = await db.scalar(
        select(DataImportTemplate).where(
            DataImportTemplate.tenant_id == imp.tenant_id,
            DataImportTemplate.system == imp.system,
            DataImportTemplate.object == obj,
        )
    )
    return dict(row.mapping) if row else {}


async def _detect(db: AsyncSession, imp: DataImport) -> None:
    parts = []
    for part in imp.parts:
        part = dict(part)
        obj = str(part["object"])
        saved = await _saved_mapping(db, imp, obj)
        part["mapping"] = fields.detect(imp.system, obj, list(part.get("headers") or []), saved)
        parts.append(part)
    imp.parts = parts
    imp.rows_total = sum(int(p.get("rows") or 0) for p in parts)
    flag_modified(imp, "parts")


async def analyse(db: AsyncSession, imp: DataImport) -> float | None:
    key = reader.source_key(imp.tenant_id, imp.id)
    try:
        data = await blobstore.get(key)
    except FileNotFoundError:
        _fail(imp, "The uploaded file is missing. Upload it again.")
        return None
    try:
        staged = await reader.stage_file(imp.tenant_id, imp.id, data, imp.file_name)
    except reader.Unreadable as error:
        _fail(imp, str(error))
        return None
    part = {**imp.parts[0], **staged}
    imp.parts = [part]
    await _detect(db, imp)
    imp.status = "mapping"
    await blobstore.delete(key)
    return None


async def fetch(db: AsyncSession, imp: DataImport) -> float | None:
    conn = await db.scalar(
        select(PluginConnection).where(
            PluginConnection.tenant_id == imp.tenant_id, PluginConnection.id == imp.connection_id
        )
    )
    if conn is None or conn.status == "disconnected":
        _fail(imp, "The account was disconnected. Connect it again and start a new import.")
        return None
    provider: Any = PROVIDERS.get(conn.plugin)
    if provider is None:
        _fail(imp, "Janus cannot pull from this account.")
        return None
    pull = Pull(imp=imp, conn=conn)
    try:
        wait: float | None = await provider.step(pull)
    except ProviderError as error:
        state = pull.state
        state["retries"] = int(state.get("retries") or 0) + 1
        pull.save_state(state)
        if error.attention or state["retries"] > 30:
            conn.status = "needs_attention" if error.attention else conn.status
            conn.last_error, conn.last_error_at = str(error)[:300], now()
            _fail(imp, str(error))
            return None
        return error.retry_in or 60
    state = pull.state
    if state.get("retries"):
        state["retries"] = 0
        pull.save_state(state)
    conn.health_checked_at = now()
    if wait is not None:
        return wait
    await _detect(db, imp)
    conn.last_event_at = now()
    if conn.status == "needs_attention":
        conn.status, conn.last_error = "connected", None
    if imp.rows_total == 0:
        _fail(imp, f"Nothing to import was found in {conn.label}.")
        return None
    imp.status = "mapping"
    return None


async def preview(db: AsyncSession, imp: DataImport) -> float | None:
    await db.execute(
        delete(DataImportIssue).where(
            DataImportIssue.import_id == imp.id, DataImportIssue.phase == "preview"
        )
    )
    ctx = await engine.load_context(db, imp, apply=False)
    for index, part in enumerate(imp.parts):
        ctx.stat(index)
        for chunk in range(int(part.get("chunks") or 0)):
            for number, cells in await reader.read_chunk(imp.tenant_id, imp.id, index, chunk):
                await engine.run_row(ctx, index, part, int(number), list(cells))
    imp.preview = {
        "parts": [
            {
                **ctx.stat(i).as_dict(),
                "owners": engine.owner_choices(ctx, i),
                "stages": engine.stage_choices(ctx, i, str(p["object"])),
            }
            for i, p in enumerate(imp.parts)
        ],
        "issues": ctx.issues,
    }
    imp.status = "ready"
    return None


def _add_counts(imp: DataImport, ctx: engine.Ctx) -> None:
    counts: dict[str, Any] = dict(imp.counts or {})
    parts = list(counts.get("parts") or [{} for _ in imp.parts])
    while len(parts) < len(imp.parts):
        parts.append({})
    for index, stats in ctx.stats.items():
        current = dict(parts[index])
        for key, value in stats.as_dict().items():
            current[key] = int(current.get(key) or 0) + value
        parts[index] = current
    made = dict(counts.get("records") or {})
    for table, value in ctx.made.items():
        made[table] = int(made.get(table) or 0) + value
    counts["parts"], counts["records"] = parts, made
    imp.counts = counts


async def _careful(
    db: AsyncSession, imp: DataImport, index: int, part: dict[str, Any], rows: list[list[Any]]
) -> engine.Ctx:
    """A chunk the database refused as a whole: row by row, each in its own savepoint."""
    ctx = await engine.load_context(db, imp, apply=True)
    for number, cells in rows:
        try:
            async with db.begin_nested():
                await engine.run_row(ctx, index, part, int(number), list(cells))
        except DBAPIError as error:
            ctx.stat(index).errors += 1
            engine.issue(
                ctx,
                index,
                int(number),
                "error",
                "The database refused this row (" + type(error.orig).__name__ + ").",
                list(cells),
            )
    return ctx


async def import_chunk(
    factory: async_sessionmaker[AsyncSession], import_id: int, tenant_id: int
) -> bool:
    """One chunk in one transaction. Returns True when the import has more to do."""
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        imp = await db.scalar(
            select(DataImport).where(DataImport.id == import_id).with_for_update()
        )
        if imp is None or imp.status != "importing":
            return False
        cursor = dict(imp.cursor or {})
        index, chunk = int(cursor.get("part") or 0), int(cursor.get("chunk") or 0)
        while index < len(imp.parts) and chunk >= int(imp.parts[index].get("chunks") or 0):
            index, chunk = index + 1, 0
        if index >= len(imp.parts):
            _finish(db, imp)
            return False
        part = imp.parts[index]
        rows = await reader.read_chunk(imp.tenant_id, imp.id, index, chunk)
        # The same lock every lead capture takes, so an enquiry arriving meanwhile and an imported
        # row for the same person never make two customers.
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"crm:{imp.tenant_id}"},
        )
        try:
            async with db.begin_nested():
                ctx = await engine.load_context(db, imp, apply=True)
                for number, cells in rows:
                    await engine.run_row(ctx, index, part, int(number), list(cells))
        except DBAPIError:
            ctx = await _careful(db, imp, index, part, rows)
        _add_counts(imp, ctx)
        imp.rows_done += len(rows)
        imp.cursor = {**cursor, "part": index, "chunk": chunk + 1}
        imp.updated_at = now()
        imp.attempts = 0
        return True


def _finish(db: AsyncSession, imp: DataImport) -> None:
    errors = sum(int(p.get("errors") or 0) for p in (imp.counts or {}).get("parts") or [])
    imp.status = "completed_with_errors" if errors else "completed"
    imp.finished_at = now()
    imp.undo_until = now() + timedelta(days=7)
    imp.claimed_at = None
    record(
        db,
        "import.completed",
        user_id=None,
        tenant_id=imp.tenant_id,
        details={
            "import_id": imp.id,
            "rows": imp.rows_done,
            "errors": errors,
            "by": imp.created_by or 0,
        },
    )


async def undo_batch(
    factory: async_sessionmaker[AsyncSession], import_id: int, tenant_id: int
) -> bool:
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        imp = await db.scalar(
            select(DataImport).where(DataImport.id == import_id).with_for_update()
        )
        if imp is None or imp.status != "undoing":
            return False
        finished = await undo.step(db, imp)
        imp.attempts = 0
        imp.updated_at = now()
        if finished:
            imp.status = "undone"
            imp.undone_at = now()
            imp.claimed_at = None
            record(
                db,
                "import.undone",
                user_id=None,
                tenant_id=imp.tenant_id,
                details={
                    "import_id": imp.id,
                    "kept": int(((imp.counts or {}).get("undo") or {}).get("kept") or 0),
                },
            )
            return False
        return True


STEPS = {"analysing": analyse, "fetching": fetch, "previewing": preview}


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_data_import()"))).first()
    if claim is None:
        return False
    tenant_id, import_id = int(claim.tenant_id), int(claim.id)
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        imp = await db.scalar(
            select(DataImport).where(DataImport.id == import_id).with_for_update()
        )
        if imp is None:
            return True
        if claim.attempts > MAX_ATTEMPTS:
            if imp.status == "undoing":
                imp.error = "Undo stopped after several tries; the rest can be deleted by hand."
                imp.status = "completed_with_errors"
            else:
                _fail(imp, "Janus tried several times and could not finish this import.")
            imp.claimed_at = None
            return True
        status = imp.status
        if status in STEPS:
            try:
                wait = await STEPS[status](db, imp)
            except Exception as error:
                log.warning(
                    json.dumps(
                        {
                            "event": "import_step_failed",
                            "import_id": imp.id,
                            "status": status,
                            "exception_type": type(error).__name__,
                        }
                    )
                )
                raise
            imp.attempts = 0
            imp.claimed_at = None
            imp.updated_at = now()
            imp.available_at = func.now() + timedelta(seconds=wait or 0)
            return True
    # Importing and undoing commit after every chunk; a step runs for a few seconds at most.
    started = time.monotonic()
    worker = import_chunk if status == "importing" else undo_batch
    more = True
    while more and time.monotonic() - started < STEP_SECONDS:
        more = await worker(factory, import_id, tenant_id)
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        imp = await db.scalar(
            select(DataImport).where(DataImport.id == import_id).with_for_update()
        )
        if imp is not None and imp.status in ("importing", "undoing"):
            imp.claimed_at = None
            imp.available_at = func.now()
    return True
