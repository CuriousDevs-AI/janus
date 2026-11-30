"""CRM work done by the worker, not while someone waits: lead scores and duplicate checks.

The API only asks (`rescore_later`, `scan_duplicates_later`): one waiting job per company, kind and
record, so ten changes to a lead in a minute rescore it once. The worker's `run_once` takes a batch
of one company's jobs and does them; every few minutes it also asks for the scores that went a day
without an event and for a duplicate check where customers were added (migration 0181).
"""

import json
import logging
import time
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.core.tenancy import set_context

log = logging.getLogger("janus")

BATCH = 50
MAX_ATTEMPTS = 5
SWEEP_EVERY = 600.0
_next_sweep = 0.0

_ENQUEUE = text(
    "INSERT INTO crm_jobs (tenant_id, kind, ref_id)"
    " SELECT :t, :kind, unnest(CAST(:ids AS bigint[]))"
    " ON CONFLICT (tenant_id, kind, ref_id) DO UPDATE"
    " SET requested_at = now(), available_at = LEAST(crm_jobs.available_at, now()),"
    " attempts = 0"
)


async def _enqueue(db: AsyncSession, tenant_id: int, kind: str, ids: list[int]) -> int:
    if not ids:
        return 0
    result = await db.execute(_ENQUEUE, {"t": tenant_id, "kind": kind, "ids": ids})
    return int(getattr(result, "rowcount", 0) or 0)


async def rescore_later(db: AsyncSession, tenant_id: int, lead_ids: int | Iterable[int]) -> None:
    """Something happened on these leads: the worker recalculates their scores shortly."""
    ids = [lead_ids] if isinstance(lead_ids, int) else [int(i) for i in lead_ids]
    await _enqueue(db, tenant_id, "lead_score", sorted(set(ids)))


async def rescore_all_later(db: AsyncSession, tenant_id: int) -> int:
    """Every open lead in the company is rescored by the worker; returns how many."""
    result = await db.execute(
        text(
            "INSERT INTO crm_jobs (tenant_id, kind, ref_id)"
            " SELECT tenant_id, 'lead_score', id FROM leads"
            " WHERE tenant_id = :t AND stage NOT IN ('converted', 'lost')"
            " ON CONFLICT (tenant_id, kind, ref_id) DO UPDATE"
            " SET requested_at = now(), available_at = LEAST(crm_jobs.available_at, now()),"
            " attempts = 0"
        ),
        {"t": tenant_id},
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def scan_duplicates_later(db: AsyncSession, tenant_id: int) -> None:
    """A customer was added or changed: the worker looks for duplicates shortly."""
    await _enqueue(db, tenant_id, "duplicate_scan", [0])


async def duplicate_scan_status(db: AsyncSession, tenant_id: int) -> tuple[datetime | None, bool]:
    """When duplicates were last looked for, and whether a check is waiting or running."""
    scanned = await db.scalar(
        text("SELECT scanned_at FROM crm_duplicate_scans WHERE tenant_id = :t"), {"t": tenant_id}
    )
    waiting = await db.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM crm_jobs WHERE tenant_id = :t"
            " AND kind = 'duplicate_scan')"
        ),
        {"t": tenant_id},
    )
    return scanned, bool(waiting)


async def _do(db: AsyncSession, tenant_id: int, kind: str, ref_id: int) -> None:
    if kind == "lead_score":
        from janus_api.core.errors import ApiError
        from janus_api.crm.scoring import calculate_lead_score

        try:
            await calculate_lead_score(db, tenant_id, ref_id)
        except ApiError:
            pass  # The lead was deleted since: nothing to score.
    elif kind == "duplicate_scan":
        from janus_api.crm.duplicates import scan

        await scan(db, tenant_id)


async def _sweep(factory: async_sessionmaker[AsyncSession]) -> None:
    global _next_sweep
    if time.monotonic() < _next_sweep:
        return
    _next_sweep = time.monotonic() + SWEEP_EVERY
    async with factory() as db, db.begin():
        await db.execute(text("SELECT public.enqueue_crm_sweeps()"))


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Does one batch of due CRM jobs; False when none is due."""
    await _sweep(factory)
    # The claim commits on its own: it counts the attempt and pushes the job back, so a job that
    # crashes the worker is retried a few minutes later and given up after five tries.
    async with factory() as db, db.begin():
        claimed = (
            await db.execute(text("SELECT * FROM public.claim_crm_jobs(:n)"), {"n": BATCH})
        ).all()
    if not claimed:
        return False
    tenant_id = int(claimed[0].tenant_id)
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        for job in claimed:
            done = job.attempts > MAX_ATTEMPTS
            if not done:
                try:
                    async with db.begin_nested():
                        await _do(db, tenant_id, str(job.kind), int(job.ref_id))
                    done = True
                except Exception as error:
                    log.warning(
                        json.dumps(
                            {
                                "event": "crm_job_failed",
                                "kind": job.kind,
                                "tenant_id": tenant_id,
                                "attempt": job.attempts,
                                "exception_type": type(error).__name__,
                            }
                        )
                    )
            if done:
                # Asked again while it ran: it stays, due now, and runs once more.
                await db.execute(
                    text("DELETE FROM crm_jobs WHERE id = :id AND requested_at = :r"),
                    {"id": job.id, "r": job.requested_at},
                )
    return True
