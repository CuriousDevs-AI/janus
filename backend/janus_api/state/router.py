"""Workspace state: the operational stores saved per company.

Reads need one of the permissions whose screens use the store (READ_PERMISSIONS): a store holds a
whole workspace's records, so membership alone is not enough. Writes need the permission for the
module that owns the store, so the server refuses a write the screens would also refuse. Each
write must name the version it was based on; a stale write is refused, never applied over newer
data.
"""

import json
from collections import Counter
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from janus_api.audit.service import record_coalesced
from janus_api.business.service import ensure_on
from janus_api.core.deps import CurrentActor, Db, request_ip, same_session
from janus_api.core.errors import ApiError
from janus_api.state import links, privacy
from janus_api.state.models import WorkspaceState

router = APIRouter(prefix="/v1", tags=["Workspace state"])

# The records whose documents janus.record-documents.v1 holds, each with the permission that
# changes the record: whoever may change an invoice adds its documents, and no one else's.
DOCUMENT_PERMISSIONS: dict[str, str] = {
    "invoice": "billing:manage",
    "credit-note": "billing:manage",
    "dispatch": "stock:adjust",
}
# Store keys the operational workspaces may save, each with the permission a write needs, or the
# ones of which any will do (what each may change is then checked by `_own_documents`).
STORE_PERMISSIONS: dict[str, str | tuple[str, ...]] = {
    # Each permission is the one the owning screen checks, so the server agrees with the screen.
    "janus.finance.v1": "billing:manage",
    "janus.period-lock.v1": "billing:manage",
    "janus.vendors.v1": "stock:adjust",
    "janus.operations.v1": "stock:adjust",
    "janus.projects.v1": "projects:manage",
    "janus.renewals.v1": "leads:read_team",
    "janus.feedback.v1": "leads:read_team",
    "janus.locations.v1": "settings:manage",
    "janus.workflow-rules.v1": "settings:manage",
    "janus.it.v1": "it:manage",
    "janus.record-documents.v1": ("billing:manage", "stock:adjust"),
    "janus.crm-records.v1": "leads:read_team",
    "janus.pipeline.v1": "settings:manage",
}
# Who may read each store: its owners, and the workspaces whose screens read it. The finance store
# holds invoices, bills and expenses, so only Finance reads it: other screens load the budget lines
# from /v1/finance/budget-lines. An empty tuple means every member, for stores that
# hold no workspace's records (company locations, documents attached to records).
READ_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "janus.finance.v1": ("billing:manage",),
    "janus.period-lock.v1": ("billing:manage", "projects:manage", "stock:adjust"),
    "janus.vendors.v1": ("billing:manage", "stock:adjust"),
    "janus.operations.v1": ("stock:adjust", "billing:manage"),
    "janus.projects.v1": ("projects:manage", "billing:manage"),
    "janus.renewals.v1": ("leads:read_team",),
    "janus.feedback.v1": ("leads:read_team",),
    "janus.locations.v1": (),
    "janus.workflow-rules.v1": ("settings:manage", "billing:manage", "stock:adjust"),
    "janus.it.v1": ("it:manage",),
    "janus.record-documents.v1": (),
    # On a live account this holds support data (tickets, their emails, ticket activity); leads,
    # deals and chats come from their own APIs, which scope them to each person.
    "janus.crm-records.v1": ("leads:read_team",),
    "janus.pipeline.v1": ("leads:read_team", "settings:manage"),
}
MAX_DOCUMENT_BYTES = 4_000_000
# How a save of each store reads in the audit log (audit/words.py); its first part picks the area.
# Saves come as people work, so one person's saves of one store within ten minutes count once.
STORE_ACTIONS: dict[str, str] = {
    "janus.finance.v1": "finance.records_saved",
    "janus.period-lock.v1": "finance.period_locks_saved",
    "janus.vendors.v1": "operations.vendors_saved",
    "janus.operations.v1": "operations.records_saved",
    "janus.projects.v1": "projects.records_saved",
    "janus.renewals.v1": "support.records_saved",
    "janus.feedback.v1": "support.records_saved",
    "janus.locations.v1": "organization.locations_saved",
    "janus.workflow-rules.v1": "business.workflow_rules_saved",
    "janus.it.v1": "it.records_saved",
    "janus.record-documents.v1": "business.record_documents_saved",
    "janus.crm-records.v1": "crm.records_saved",
    "janus.pipeline.v1": "crm.pipeline_saved",
}
assert set(STORE_ACTIONS) == set(STORE_PERMISSIONS)
# The department workspace whose records each store holds: while the Owner has that workspace
# switched off, its store is refused like the rest of its routes (business/access.py).
STORE_WORKSPACES: dict[str, str] = {
    "janus.finance.v1": "finance_accounting",
    "janus.period-lock.v1": "finance_accounting",
    "janus.vendors.v1": "operations_inventory",
    "janus.operations.v1": "operations_inventory",
    "janus.projects.v1": "projects_delivery",
    "janus.renewals.v1": "customer_support",
    "janus.feedback.v1": "customer_support",
    "janus.it.v1": "it_infrastructure",
    "janus.crm-records.v1": "customer_support",
    "janus.pipeline.v1": "crm_sales",
}


class StateOut(BaseModel):
    store_key: str
    version: int
    data: dict[str, Any] | None


class StateWrite(BaseModel):
    data: dict[str, Any]
    # The version this save is based on. 0 means the store has never been saved.
    expected_version: int = Field(ge=0)


def _store(store_key: str) -> str:
    if store_key not in STORE_PERMISSIONS:
        raise ApiError("not_found", "Store not found.", 404)
    return store_key


async def _workspace_on(db: Db, tenant_id: int, key: str) -> None:
    if key in STORE_WORKSPACES:
        await ensure_on(db, tenant_id, STORE_WORKSPACES[key])


def _may_write(key: str, permissions: list[str]) -> bool:
    needed = STORE_PERMISSIONS[key]
    return any(p in permissions for p in ((needed,) if isinstance(needed, str) else needed))


def _own_documents(
    permissions: list[str], stored: dict[str, Any] | None, sent: dict[str, Any]
) -> None:
    """Refuses a save that adds, changes or removes a document on a record this person may not
    change. Entries of other kinds (leads', deals' and customers', moved out by migration 0182)
    may only go."""

    def documents(data: dict[str, Any] | None) -> list[Any]:
        state = (data or {}).get("state")
        rows = state.get("documents") if isinstance(state, dict) else None
        return rows if isinstance(rows, list) else []

    def others(data: dict[str, Any] | None, *, moved: bool) -> Counter[str]:
        # Counted, so a second copy of someone else's document is one more, not the same one.
        found: Counter[str] = Counter()
        for row in documents(data):
            kind = row.get("recordKind") if isinstance(row, dict) else None
            needed = DOCUMENT_PERMISSIONS.get(kind) if isinstance(kind, str) else None
            if needed not in permissions and (needed or moved):
                found[json.dumps(row, sort_keys=True)] += 1
        return found

    def shared_ids(data: dict[str, Any] | None) -> set[str]:
        """Ids that more than one document has: removing one would remove the other."""
        ids = Counter(
            row["id"]
            for row in documents(data)
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        )
        return {key for key, times in ids.items() if times > 1}

    if others(sent, moved=True) - others(stored, moved=True) or others(
        stored, moved=False
    ) - others(sent, moved=False):
        raise ApiError("forbidden", "You can only change documents on records you may change.", 403)
    # Ones saved before this rule do not stop other changes.
    if shared_ids(sent) - shared_ids(stored):
        raise ApiError("duplicate_document", "Two documents cannot have the same id.", 422)


@router.get(
    "/workspace-state/{store_key}",
    response_model=StateOut,
    dependencies=[Depends(same_session)],
)
async def read_state(store_key: str, actor: CurrentActor, db: Db) -> StateOut:
    key = _store(store_key)
    allowed = READ_PERMISSIONS[key]
    if allowed and not any(permission in actor.permissions for permission in allowed):
        raise ApiError("forbidden", "You do not have permission to see this workspace.", 403)
    await _workspace_on(db, actor.session.tenant_id, key)
    row = await db.scalar(
        select(WorkspaceState).where(
            WorkspaceState.tenant_id == actor.session.tenant_id,
            WorkspaceState.store_key == key,
        )
    )
    if row is None:
        return StateOut(store_key=key, version=0, data=None)
    data = await privacy.cleared(db, actor.session.tenant_id, key, row.data)
    return StateOut(store_key=key, version=row.version, data=data)


@router.put(
    "/workspace-state/{store_key}",
    response_model=StateOut,
    dependencies=[Depends(same_session)],
)
async def write_state(
    store_key: str, data: StateWrite, actor: CurrentActor, db: Db, request: Request
) -> StateOut:
    key = _store(store_key)
    if not _may_write(key, actor.permissions):
        raise ApiError("forbidden", "You do not have permission to change this workspace.", 403)
    if len(str(data.data)) > MAX_DOCUMENT_BYTES:
        raise ApiError("too_large", "This workspace is too large to save in one go.", 413)
    await _workspace_on(db, actor.session.tenant_id, key)
    row = await db.scalar(
        select(WorkspaceState)
        .where(WorkspaceState.tenant_id == actor.session.tenant_id, WorkspaceState.store_key == key)
        .with_for_update()
    )
    current = row.version if row else 0
    if data.expected_version != current:
        raise ApiError(
            "version_conflict",
            "Someone else changed this workspace. Reload to see the latest before saving again.",
            409,
        )
    # A browser open since before a customer's erasure sends their details again with its save.
    sent = privacy.keep_erased(key, row.data, data.data) if row else data.data
    if key == "janus.record-documents.v1":
        # After the erased details are back out, which are no change of this person's.
        _own_documents(actor.permissions, row.data if row else None, sent)
    if key == links.PROJECTS:
        sent = await links.own_links(db, actor, row.data if row else None, sent)
    sent = await privacy.cleared(db, actor.session.tenant_id, key, sent)
    if row is None:
        row = WorkspaceState(
            tenant_id=actor.session.tenant_id,
            store_key=key,
            data=sent,
            version=1,
            updated_by=actor.user.id,
        )
        db.add(row)
    else:
        row.data = sent
        row.version = current + 1
        row.updated_by = actor.user.id
    await db.flush()
    await record_coalesced(
        db,
        STORE_ACTIONS[key],
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=request_ip(request),
        details={"store": key, "version": row.version},
        same=("store",),
    )
    return StateOut(store_key=key, version=row.version, data=row.data)
