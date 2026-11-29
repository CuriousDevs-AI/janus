"""Undoing an import: delete what it created, put back what it filled in.

Records go in dependency order (notes and activities, then deals, leads, their receipts, people,
companies), a batch at a time. Anything the team has worked on since (a note, a call or a deal
someone added, a chat) is kept: the database refuses to delete a record something else still
points at, and Janus checks notes, which would otherwise go with their lead. Kept records are
counted and the import says so.
"""

from typing import Any

from sqlalchemy import delete, exists, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.tenancy import current_tenant
from janus_api.crm.models import (
    Activity,
    Contact,
    CrmAccount,
    CustomerNote,
    Deal,
    Lead,
    LeadNote,
)
from janus_api.imports.models import DataImport, DataImportLink
from janus_api.sources.models import IngestReceipt

BATCH = 500
ORDER: tuple[tuple[str, Any], ...] = (
    ("crm_activities", Activity),
    ("lead_notes", LeadNote),
    ("customer_notes", CustomerNote),
    ("deals", Deal),
    ("leads", Lead),
    ("ingest_receipts", IngestReceipt),
    ("contacts", Contact),
    ("crm_accounts", CrmAccount),
)
MODELS = dict(ORDER)


def _guard(table: str, model: Any) -> list[Any]:
    """Extra conditions for deleting a record: nothing the team added since depends on it."""
    if table == "leads":
        return [
            ~exists().where(LeadNote.tenant_id == model.tenant_id, LeadNote.lead_id == model.id),
            ~exists().where(Activity.tenant_id == model.tenant_id, Activity.lead_id == model.id),
            ~exists().where(Deal.tenant_id == model.tenant_id, Deal.lead_id == model.id),
        ]
    if table == "contacts":
        return [
            ~exists().where(Lead.tenant_id == model.tenant_id, Lead.contact_id == model.id),
            ~exists().where(
                CustomerNote.tenant_id == model.tenant_id, CustomerNote.contact_id == model.id
            ),
            ~exists().where(Activity.tenant_id == model.tenant_id, Activity.contact_id == model.id),
        ]
    if table == "crm_accounts":
        return [
            ~exists().where(Contact.tenant_id == model.tenant_id, Contact.account_id == model.id)
        ]
    if table == "deals":
        return [
            ~exists().where(Activity.tenant_id == model.tenant_id, Activity.deal_id == model.id)
        ]
    if table == "ingest_receipts":
        return [~exists().where(Lead.tenant_id == model.tenant_id, Lead.receipt_id == model.id)]
    return []


async def _delete(db: AsyncSession, table: str, ids: list[int]) -> int:
    """Deletes what may go; returns how many were deleted."""
    model = MODELS[table]
    statement = (
        delete(model)
        .where(model.tenant_id == current_tenant(), model.id.in_(ids))
        .where(*_guard(table, model))
    )
    try:
        async with db.begin_nested():
            result = await db.execute(statement)
            return int(result.rowcount or 0)  # type: ignore[attr-defined]
    except DBAPIError:
        pass
    # Something else still points at one of them: one at a time, keeping those.
    done = 0
    for record_id in ids:
        try:
            async with db.begin_nested():
                result = await db.execute(
                    delete(model)
                    .where(model.tenant_id == current_tenant(), model.id == record_id)
                    .where(*_guard(table, model))
                )
                done += int(result.rowcount or 0)  # type: ignore[attr-defined]
        except DBAPIError:
            continue
    return done


async def _revert(db: AsyncSession, links: list[DataImportLink]) -> None:
    for item in links:
        model = MODELS.get(item.record_table)
        if model is None or not item.filled:
            continue
        record = await db.get(model, item.record_id)
        if record is None:
            continue
        for name, (old, new) in item.filled.items():
            current = getattr(record, name, None)
            if current is not None and str(current) == str(new):
                setattr(record, name, old)
    await db.flush()


async def step(db: AsyncSession, imp: DataImport) -> bool:
    """One batch of the undo. Returns True when the undo is finished."""
    counts: dict[str, Any] = dict(imp.counts or {})
    undo = dict(counts.get("undo") or {"deleted": 0, "kept": 0})
    filled = list(
        (
            await db.scalars(
                select(DataImportLink)
                .where(DataImportLink.import_id == imp.id, DataImportLink.created.is_(False))
                .order_by(DataImportLink.id)
                .limit(BATCH)
            )
        ).all()
    )
    if filled:
        await _revert(db, filled)
        await db.execute(
            delete(DataImportLink).where(DataImportLink.id.in_([f.id for f in filled]))
        )
        counts["undo"] = undo
        imp.counts = counts
        return False
    for table, _ in ORDER:
        links = list(
            (
                await db.scalars(
                    select(DataImportLink)
                    .where(
                        DataImportLink.import_id == imp.id,
                        DataImportLink.record_table == table,
                        DataImportLink.created.is_(True),
                    )
                    .order_by(DataImportLink.id)
                    .limit(BATCH)
                )
            ).all()
        )
        if not links:
            continue
        ids = sorted({link.record_id for link in links})
        deleted = await _delete(db, table, ids)
        undo["deleted"] = int(undo["deleted"]) + deleted
        undo["kept"] = int(undo["kept"]) + len(ids) - deleted
        if table in ("leads", "contacts", "crm_accounts", "deals"):
            per = dict(undo.get("keptBy") or {})
            per[table] = int(per.get(table, 0)) + len(ids) - deleted
            undo["keptBy"] = per
        await db.execute(delete(DataImportLink).where(DataImportLink.id.in_([x.id for x in links])))
        counts["undo"] = undo
        imp.counts = counts
        return False
    # Nothing left: records the team kept no longer point back at this import.
    counts["undo"] = undo
    imp.counts = counts
    return True
