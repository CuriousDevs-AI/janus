"""The importer's API side: start an import (a file, or a pull from a connected CRM), save the
mapping and choices (which re-runs the dry run), start, cancel and undo it, the error report,
and connecting Zoho CRM, HubSpot and LeadSquared accounts. The heavy work is the worker's
(imports/worker.py); every change here only moves an import to its next state."""

import csv
import hashlib
import io
import json
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core import blobstore
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.crm.crm_workspace import DEFAULT_STAGES, ensure_default_crm
from janus_api.crm.models import CrmWorkspace
from janus_api.crm.service import manual_connection
from janus_api.imports import fields, reader, schemas
from janus_api.imports.engine import LEAD_STAGES
from janus_api.imports.models import (
    DataImport,
    DataImportIssue,
    DataImportTemplate,
    ImportOAuthState,
)
from janus_api.imports.providers import hubspot, leadsquared, zoho
from janus_api.imports.providers.http import ProviderError
from janus_api.org.models import Membership
from janus_api.org.service import lock_workspace
from janus_api.plugins.models import PluginConnection
from janus_api.plugins.service import scope_of, validate_crm

UNDO_DAYS = 7
API_PLUGINS = {"zoho_crm": "oauth", "hubspot": "oauth", "leadsquared": "api_key"}
STATUS_LABEL = {
    "analysing": "Reading the file",
    "fetching": "Fetching from the old CRM",
    "mapping": "Waiting for you to check the columns",
    "previewing": "Checking every row (dry run)",
    "ready": "Ready to import",
    "importing": "Importing",
    "completed": "Imported",
    "completed_with_errors": "Imported, some rows failed",
    "failed": "Failed",
    "undoing": "Undoing",
    "undone": "Undone",
    "cancelled": "Cancelled",
}
OPEN = ("analysing", "fetching", "mapping", "previewing", "ready")
FILE_TYPES = {
    "text/csv",
    "text/plain",
    "application/csv",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/octet-stream",
}


def _api_status(plugin: str) -> tuple[bool, str]:
    if plugin == "zoho_crm":
        return (
            zoho.configured(),
            ""
            if zoho.configured()
            else "Sign in with Zoho is waiting for Janus's Zoho app to be approved on this server. "
            "Until then, export from Zoho and import the files.",
        )
    if plugin == "hubspot":
        return (
            hubspot.configured(),
            ""
            if hubspot.configured()
            else "Sign in with HubSpot is waiting for Janus's HubSpot app to be approved on this "
            "server. Until then, export from HubSpot and import the files.",
        )
    if plugin == "leadsquared":
        return True, "Paste your LeadSquared Access Key and Secret Key (an admin's)."
    return False, ""


def catalog() -> schemas.CatalogOut:
    systems = []
    for spec in fields.SYSTEMS.values():
        method = API_PLUGINS.get(spec.plugin)
        available, note = _api_status(spec.plugin) if method else (False, "")
        systems.append(
            schemas.SystemOut(
                key=spec.key,
                name=spec.name,
                plugin=spec.plugin,
                objects=list(spec.objects),
                defaultObject=spec.default_object,
                exportSteps=list(spec.export_steps),
                api=method,
                apiAvailable=available,
                apiNote=note,
            )
        )
    return schemas.CatalogOut(
        systems=systems,
        objects=[
            schemas.ObjectOut(
                key=obj,
                label=fields.OBJECT_LABEL[obj],
                fields=[
                    schemas.FieldOut(key=f, label=fields.LABELS[f]) for f in fields.FIELDS[obj]
                ],
            )
            for obj in fields.OBJECT_ORDER
        ],
        maxRows=reader.MAX_ROWS,
        maxBytes=reader.MAX_BYTES,
        undoDays=UNDO_DAYS,
    )


def system_for_plugin(plugin: str) -> str:
    for spec in fields.SYSTEMS.values():
        if spec.plugin == plugin:
            return spec.key
    return "generic"


# ── Reading imports ───────────────────────────────────────────────────────────────────────────


async def _in_scope(db: AsyncSession, actor: Actor) -> Select[tuple[DataImport]]:
    """The imports into the CRM workspaces this person may use; the rest are not found."""
    scope = await scope_of(db, actor)
    return select(DataImport).where(
        DataImport.tenant_id == scope.tenant_id, *scope.workspace(DataImport.crm_id)
    )


async def _get(db: AsyncSession, actor: Actor, import_id: int, *, lock: bool = False) -> DataImport:
    query = (await _in_scope(db, actor)).where(DataImport.id == import_id)
    if lock:
        query = query.with_for_update()
    imp = await db.scalar(query)
    if imp is None:
        raise ApiError("not_found", "Import not found.", 404)
    return imp


def _can_undo(imp: DataImport) -> bool:
    return (
        imp.status in ("completed", "completed_with_errors", "cancelled")
        and imp.started_at is not None
        and imp.undo_until is not None
        and imp.undo_until > now()
    )


def _counts(imp: DataImport) -> list[schemas.PartCounts]:
    rows = (imp.counts or {}).get("parts") or []
    return [
        schemas.PartCounts(
            **{k: int(v) for k, v in r.items() if k in schemas.PartCounts.model_fields}
        )
        for r in rows
    ]


async def _user_names(db: AsyncSession, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.name).where(User.id.in_(ids)))
    return {int(i): str(n or "") for i, n in rows.all()}


async def _crm_names(db: AsyncSession, tenant_id: int) -> dict[int, str]:
    rows = await db.execute(
        select(CrmWorkspace.id, CrmWorkspace.name).where(CrmWorkspace.tenant_id == tenant_id)
    )
    return {int(i): str(n) for i, n in rows.all()}


async def _out(
    db: AsyncSession,
    imp: DataImport,
    names: dict[int, str] | None = None,
    crms: dict[int, str] | None = None,
) -> schemas.ImportOut:
    if names is None:
        names = await _user_names(db, {imp.created_by} if imp.created_by else set())
    if crms is None:
        crms = await _crm_names(db, imp.tenant_id)
    spec = fields.SYSTEMS.get(imp.system)
    counts = imp.counts or {}
    return schemas.ImportOut(
        id=str(imp.id),
        system=imp.system,
        systemName=spec.name if spec else imp.system,
        origin="api" if imp.origin == "api" else "file",
        connectionId=str(imp.connection_id) if imp.connection_id else None,
        crmId=str(imp.crm_id) if imp.crm_id else None,
        crmName=crms.get(imp.crm_id) if imp.crm_id else None,
        status=imp.status,
        statusLabel=STATUS_LABEL.get(imp.status, imp.status),
        fileName=imp.file_name,
        objects=[str(p.get("object")) for p in imp.parts or []],
        rowsTotal=imp.rows_total,
        rowsDone=imp.rows_done,
        counts=_counts(imp),
        created={k: int(v) for k, v in (counts.get("records") or {}).items()},
        undo=counts.get("undo"),
        error=imp.error,
        createdBy=names.get(imp.created_by) if imp.created_by else None,
        createdAt=imp.created_at,
        finishedAt=imp.finished_at,
        undoUntil=imp.undo_until,
        undoneAt=imp.undone_at,
        canUndo=_can_undo(imp),
    )


async def list_imports(
    db: AsyncSession, actor: Actor, system: str | None, limit: int
) -> list[schemas.ImportOut]:
    query = await _in_scope(db, actor)
    if system:
        query = query.where(DataImport.system == system)
    rows = list((await db.scalars(query.order_by(DataImport.id.desc()).limit(limit))).all())
    users = {r.created_by for r in rows if r.created_by}
    names = await _user_names(db, users)
    crms = await _crm_names(db, actor.session.tenant_id)
    return [await _out(db, r, names, crms) for r in rows]


async def detail(db: AsyncSession, actor: Actor, import_id: int) -> schemas.ImportDetail:
    tenant_id = actor.session.tenant_id
    imp = await _get(db, actor, import_id)
    base = await _out(db, imp)
    stages = DEFAULT_STAGES
    if imp.crm_id:
        found = await db.scalar(
            select(CrmWorkspace.pipeline_stages).where(
                CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.id == imp.crm_id
            )
        )
        stages = list(found or DEFAULT_STAGES)
    members = (
        await db.execute(
            select(User.id, User.name, User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.tenant_id == tenant_id, Membership.status == "active")
            .order_by(User.name)
        )
    ).all()
    preview = (imp.preview or {}).get("parts") or []
    parts = []
    for index, part in enumerate(imp.parts or []):
        obj = str(part.get("object"))
        parts.append(
            schemas.PartOut(
                object=obj,
                label=fields.OBJECT_LABEL.get(obj, obj),
                headers=list(part.get("headers") or []),
                sample=[list(r) for r in (part.get("sample") or [])][:5],
                rows=int(part.get("rows") or 0),
                mapping=dict(part.get("mapping") or {}),
                note=str(part.get("note") or ""),
            )
        )
        del index
    return schemas.ImportDetail(
        **base.model_dump(),
        parts=parts,
        preview=[
            schemas.PartPreview(
                **{
                    k: int(p.get(k) or 0)
                    for k in ("created", "merged", "skipped", "errors", "warnings")
                },
                owners=[
                    schemas.Choice(
                        value=o["value"],
                        count=o["count"],
                        target=o.get("userId"),
                        matched=bool(o.get("matched")),
                    )
                    for o in p.get("owners", [])
                ],
                stages=[
                    schemas.Choice(value=s["value"], count=s["count"], target=s.get("stage"))
                    for s in p.get("stages", [])
                ],
            )
            for p in preview
        ],
        options=dict(imp.options or {}),
        stageTargets={
            "leads": [schemas.FieldOut(key=s, label=s.capitalize()) for s in LEAD_STAGES],
            "deals": [schemas.FieldOut(key=str(s["key"]), label=str(s["label"])) for s in stages],
        },
        members=[
            schemas.FieldOut(key=str(m[0]), label=f"{m[1] or m[2]} ({m[2]})") for m in members
        ],
        fetchNote=_fetch_note(imp),
    )


def _fetch_note(imp: DataImport) -> str:
    state = (imp.cursor or {}).get("fetch") or {}
    if imp.status != "fetching":
        dropped = int(state.get("dropped") or 0)
        return (
            f"{dropped:,} website visits and email opens were left out of activities."
            if dropped
            else ""
        )
    if imp.system == "zoho_crm":
        item = next((m for m in state.get("modules") or [] if not m.get("done")), None)
        if item:
            return (
                f"Zoho is preparing {item['module']} (Bulk Read export)…"
                if item.get("job")
                else f"Asking Zoho for {item['module']}…"
            )
    fetched = sum(int(p.get("rows") or 0) for p in imp.parts or [])
    return f"{fetched:,} records fetched so far…"


async def issues(
    db: AsyncSession,
    actor: Actor,
    import_id: int,
    severity: str | None,
    after_id: int,
    limit: int,
) -> list[schemas.IssueOut]:
    imp = await _get(db, actor, import_id)
    phase = _report_phase(imp)
    query = select(DataImportIssue).where(
        DataImportIssue.tenant_id == imp.tenant_id,
        DataImportIssue.import_id == imp.id,
        DataImportIssue.phase == phase,
        DataImportIssue.id > after_id,
    )
    if severity:
        query = query.where(DataImportIssue.severity == severity)
    rows = (await db.scalars(query.order_by(DataImportIssue.id).limit(limit))).all()
    return [
        schemas.IssueOut(
            id=str(r.id),
            part=r.part,
            rowNumber=r.row_number,
            severity=r.severity,
            message=r.message,
            row=list(r.row or []),
        )
        for r in rows
    ]


def _report_phase(imp: DataImport) -> str:
    return "import" if imp.started_at is not None else "preview"


async def error_report(db: AsyncSession, actor: Actor, import_id: int) -> tuple[str, bytes]:
    """The rows that failed or were skipped (and warnings), with their original cells, as CSV
    (UTF-8 with BOM, so Excel shows Hindi correctly)."""
    imp = await _get(db, actor, import_id)
    out = io.StringIO()
    writer = csv.writer(out)
    width = max((len(p.get("headers") or []) for p in imp.parts or []), default=0)
    first_headers = (
        list((imp.parts or [{}])[0].get("headers") or []) if len(imp.parts or []) == 1 else []
    )
    writer.writerow(
        [
            "Part",
            "Row",
            "Result",
            "Why",
            *(first_headers or [f"Column {i + 1}" for i in range(width)]),
        ]
    )
    rows = await db.scalars(
        select(DataImportIssue)
        .where(
            DataImportIssue.tenant_id == imp.tenant_id,
            DataImportIssue.import_id == imp.id,
            DataImportIssue.phase == _report_phase(imp),
        )
        .order_by(DataImportIssue.part, DataImportIssue.row_number, DataImportIssue.id)
    )
    labels = {"error": "Failed", "skipped": "Skipped", "warning": "Imported with a warning"}
    for issue in rows:
        obj = (
            str((imp.parts or [])[issue.part].get("object"))
            if issue.part < len(imp.parts or [])
            else ""
        )
        writer.writerow(
            [
                fields.OBJECT_LABEL.get(obj, obj),
                issue.row_number,
                labels.get(issue.severity, issue.severity),
                issue.message,
                *[_safe(c) for c in issue.row or []],
            ]
        )
    name = f"janus-import-{imp.id}-report.csv"
    return name, ("﻿" + out.getvalue()).encode()


def _safe(value: str) -> str:
    """Spreadsheet formula injection guard for cells written back out."""
    return f"'{value}" if value[:1] in ("=", "+", "-", "@") and not value[1:2].isdigit() else value


# ── Starting and steering imports ─────────────────────────────────────────────────────────────


async def _crm(db: AsyncSession, actor: Actor, crm_id: int | None) -> int:
    """The workspace an import goes into, the default when none is chosen: one this person may
    use, by the same check as a source's."""
    # Before the scope is read: a company without a default gets one here.
    default = await ensure_default_crm(db, actor.session.tenant_id, actor.user.id)
    return await validate_crm(db, await scope_of(db, actor), crm_id) or default


async def upload(
    db: AsyncSession,
    actor: Actor,
    system: str,
    obj: str,
    crm_id: int | None,
    file_name: str,
    content_type: str,
    body: bytes,
    ip: str,
) -> schemas.ImportOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    spec = fields.SYSTEMS.get(system)
    if spec is None:
        raise ApiError("unknown_system", "Choose where the file comes from.", 422)
    if obj not in spec.objects:
        raise ApiError(
            "invalid_object",
            f"{spec.name} files can hold: "
            + ", ".join(fields.OBJECT_LABEL[o] for o in spec.objects)
            + ".",
            422,
        )
    if content_type.split(";")[0].strip().lower() not in FILE_TYPES:
        raise ApiError("invalid_content_type", "Upload a CSV or Excel (.xlsx) file.", 415)
    if not body:
        raise ApiError("empty_file", "The file is empty.", 422)
    if len(body) > reader.MAX_BYTES:
        raise ApiError("payload_too_large", "Upload a file of up to 50 MB.", 413)
    name = (file_name or "import.csv").strip()[:255]
    if not name.lower().endswith((".csv", ".txt", ".xlsx", ".xlsm", ".tsv")):
        raise ApiError(
            "invalid_file", "Upload a .csv or .xlsx file (save older .xls as .xlsx).", 415
        )
    crm = await _crm(db, actor, crm_id)
    receipts = await manual_connection(db, tenant_id)
    imp = DataImport(
        tenant_id=tenant_id,
        system=system,
        origin="file",
        crm_id=crm,
        status="analysing",
        file_name=name,
        file_bytes=len(body),
        parts=[{"object": obj, "headers": [], "rows": 0, "chunks": 0}],
        options={"dedupe": "merge", "defaultOwnerId": "me", "customerStage": "converted"},
        receipt_connection_id=receipts.id,
        created_by=user_id,
    )
    db.add(imp)
    await db.flush()
    await blobstore.put(reader.source_key(tenant_id, imp.id), body)
    record(
        db,
        "import.uploaded",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"import_id": imp.id, "system": system, "object": obj, "bytes": len(body)},
    )
    await db.flush()
    return await _out(db, imp)


async def save_settings(
    db: AsyncSession, actor: Actor, import_id: int, data: schemas.ImportSettings
) -> schemas.ImportDetail:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    imp = await _get(db, actor, import_id, lock=True)
    if imp.status not in ("mapping", "ready", "previewing"):
        raise ApiError("import_locked", "This import can no longer be changed.", 409)
    parts = [dict(p) for p in imp.parts]
    if data.mappings:
        if len(data.mappings) != len(parts):
            raise ApiError("invalid_mapping", "Send one column mapping per part.", 422)
        for part, mapping in zip(parts, data.mappings, strict=True):
            allowed = set(fields.FIELDS[str(part["object"])])
            headers = set(part.get("headers") or [])
            clean = {h: f for h, f in mapping.items() if h in headers and f in allowed}
            part["mapping"] = {h: clean.get(h, "") for h in part.get("headers") or []}
    for part in parts:
        _check_mapping(part)
    if data.crmId is not None:
        imp.crm_id = await _crm(db, actor, data.crmId)
    members = set(
        (
            await db.scalars(
                select(Membership.user_id).where(
                    Membership.tenant_id == tenant_id, Membership.status == "active"
                )
            )
        ).all()
    )
    owner_map = {
        k: v
        for k, v in data.ownerMap.items()
        if v in ("", "none") or (v.isdigit() and int(v) in members)
    }
    default = data.defaultOwnerId
    if default not in ("me", "none") and not (default.isdigit() and int(default) in members):
        raise ApiError("invalid_owner", "The default owner is not an active member.", 422)
    imp.parts = parts
    imp.options = {
        "dedupe": data.dedupe,
        "defaultOwnerId": default,
        "customerStage": data.customerStage,
        "ownerMap": owner_map,
        "stageMap": data.stageMap,
    }
    imp.status = "previewing"
    imp.available_at = func.now()  # the clock it is claimed by
    imp.claimed_at = None
    imp.attempts = 0
    imp.updated_at = now()
    if data.saveTemplate:
        for part in parts:
            await _save_template(db, tenant_id, user_id, imp.system, part, data.stageMap)
    await db.flush()
    return await detail(db, actor, imp.id)


def _check_mapping(part: dict[str, Any]) -> None:
    obj = str(part["object"])
    chosen = set((part.get("mapping") or {}).values())
    needs = {
        "leads": ({"phone", "email"}, "Map a column to Phone or Email for leads."),
        "customers": (
            {"phone", "email", "name", "first_name"},
            "Map a column to the name, phone or email for customers.",
        ),
        "companies": ({"company"}, "Map a column to the company name."),
        "deals": (
            {
                "deal_name",
                "amount",
                "contact_external_id",
                "phone",
                "email",
                "company",
                "contact_name",
            },
            "Map the deal's name, amount or customer.",
        ),
        "activities": ({"subject", "body"}, "Map a column to the subject or the note text."),
    }[obj]
    if not chosen & needs[0]:
        raise ApiError("invalid_mapping", needs[1], 422)


async def _save_template(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    system: str,
    part: dict[str, Any],
    stage_map: dict[str, dict[str, str]],
) -> None:
    obj = str(part["object"])
    mapping = {h: f for h, f in (part.get("mapping") or {}).items()}
    row = await db.scalar(
        select(DataImportTemplate).where(
            DataImportTemplate.tenant_id == tenant_id,
            DataImportTemplate.system == system,
            DataImportTemplate.object == obj,
        )
    )
    stages = stage_map.get("deals" if obj == "deals" else "leads", {})
    if row is None:
        db.add(
            DataImportTemplate(
                tenant_id=tenant_id,
                system=system,
                object=obj,
                mapping=mapping,
                stage_map=stages,
                updated_by=user_id,
            )
        )
    else:
        row.mapping = {**row.mapping, **mapping}
        row.stage_map = {**row.stage_map, **stages}
        row.updated_by, row.updated_at = user_id, now()
        flag_modified(row, "mapping")


async def start(db: AsyncSession, actor: Actor, import_id: int, ip: str) -> schemas.ImportOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    imp = await _get(db, actor, import_id, lock=True)
    if imp.status != "ready":
        raise ApiError("not_ready", "Check the dry run first; the import starts from there.", 409)
    imp.status = "importing"
    imp.started_at = now()
    imp.cursor = {**(imp.cursor or {}), "part": 0, "chunk": 0}
    imp.rows_done = 0
    imp.counts = {}
    imp.available_at = func.now()
    imp.claimed_at = None
    imp.attempts = 0
    imp.updated_at = now()
    record(
        db,
        "import.started",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"import_id": imp.id, "rows": imp.rows_total},
    )
    await db.flush()
    return await _out(db, imp)


async def cancel(db: AsyncSession, actor: Actor, import_id: int) -> schemas.ImportOut:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    imp = await _get(db, actor, import_id, lock=True)
    if imp.status not in (*OPEN, "importing"):
        raise ApiError("import_locked", "This import has already finished.", 409)
    if imp.status == "importing":
        imp.undo_until = now() + timedelta(days=UNDO_DAYS)
        imp.finished_at = now()
    imp.status = "cancelled"
    imp.updated_at = now()
    await db.flush()
    return await _out(db, imp)


async def undo(db: AsyncSession, actor: Actor, import_id: int, ip: str) -> schemas.ImportOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    imp = await _get(db, actor, import_id, lock=True)
    if not _can_undo(imp):
        raise ApiError(
            "cannot_undo",
            f"Only a finished import can be undone, within {UNDO_DAYS} days of running it.",
            409,
        )
    imp.status = "undoing"
    imp.undone_by = user_id
    imp.available_at = func.now()
    imp.claimed_at = None
    imp.attempts = 0
    imp.updated_at = now()
    record(
        db,
        "import.undo_requested",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"import_id": imp.id},
    )
    await db.flush()
    return await _out(db, imp)


# ── Connected CRMs ────────────────────────────────────────────────────────────────────────────


def _connection_out(conn: PluginConnection) -> schemas.ImportConnectionOut:
    config = conn.config or {}
    if conn.plugin == "zoho_crm":
        detail = f"Zoho data centre: {zoho.DC_NAMES.get(str(config.get('dc')), config.get('dc'))}"
    elif conn.plugin == "hubspot":
        detail = f"HubSpot account {config.get('hub_id') or ''}".strip()
    else:
        detail = f"Host {config.get('host', '')}" + (
            f" · opportunity type {config['opportunity_event']}"
            if config.get("opportunity_event")
            else ""
        )
    if conn.status == "disconnected":
        health, reason = "disconnected", "Disconnected. Connect it again to import more."
    elif conn.status == "needs_attention":
        health, reason = "needs_attention", conn.last_error or "Needs attention."
    else:
        health, reason = (
            "connected",
            ("Connected. Nothing imported yet." if conn.last_event_at is None else "Working."),
        )
    return schemas.ImportConnectionOut(
        id=str(conn.id),
        plugin=conn.plugin,
        label=conn.label,
        status=conn.status,
        health=health,
        healthReason=reason,
        detail=detail,
        lastError=conn.last_error,
        lastEventAt=conn.last_event_at,
        createdAt=conn.created_at,
    )


async def connections(
    db: AsyncSession, tenant_id: int, plugin: str | None
) -> list[schemas.ImportConnectionOut]:
    query = select(PluginConnection).where(
        PluginConnection.tenant_id == tenant_id,
        PluginConnection.plugin.in_(tuple(API_PLUGINS)),
    )
    if plugin:
        query = query.where(PluginConnection.plugin == plugin)
    rows = (await db.scalars(query.order_by(PluginConnection.id))).all()
    return [_connection_out(r) for r in rows]


async def _connection(db: AsyncSession, tenant_id: int, connection_id: int) -> PluginConnection:
    conn = await db.scalar(
        select(PluginConnection).where(
            PluginConnection.tenant_id == tenant_id,
            PluginConnection.id == connection_id,
            PluginConnection.plugin.in_(tuple(API_PLUGINS)),
        )
    )
    if conn is None:
        raise ApiError("not_found", "Connection not found.", 404)
    return conn


def _hash(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


async def oauth_start(
    db: AsyncSession, actor: Actor, provider: str, data: schemas.OAuthStart
) -> schemas.OAuthUrl:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    if provider not in ("zoho_crm", "hubspot"):
        raise ApiError("not_found", "Unknown provider.", 404)
    available, note = _api_status(provider)
    if not available:
        raise ApiError("plugin_unavailable", note, 422)
    # The company id leads the state so the callback (which has no session) knows whose it is;
    # the random part is the secret, and only its hash is kept.
    state = f"{tenant_id}.{secrets.token_urlsafe(32)}"
    db.add(
        ImportOAuthState(
            tenant_id=tenant_id,
            user_id=user_id,
            provider=provider,
            state_hash=_hash(state),
            data={"label": data.label or "", "dc": data.dc},
            expires_at=now() + timedelta(minutes=15),
        )
    )
    await db.flush()
    url = (
        zoho.authorize_url(data.dc, state)
        if provider == "zoho_crm"
        else hubspot.authorize_url(state)
    )
    return schemas.OAuthUrl(url=url)


def _back(plugin: str, **params: str) -> str:
    base = get_settings().frontend_url.rstrip("/")
    return f"{base}/plugins?{urlencode({'workspace': 'business', 'plugin': plugin, **params})}"


async def oauth_callback(
    db: AsyncSession,
    provider: str,
    code: str | None,
    state: str | None,
    error: str | None,
    location: str | None,
    accounts_server: str | None,
) -> str:
    """Finishes a sign-in; returns where to send the browser (Plugins, with the result)."""
    from janus_api.core.tenancy import set_context

    if provider not in ("zoho_crm", "hubspot") or not state or "." not in state:
        return _back(provider, import_error="The sign-in link was not valid. Try again.")
    prefix = state.split(".", 1)[0]
    if not prefix.isdigit():
        return _back(provider, import_error="The sign-in link was not valid. Try again.")
    tenant_id = int(prefix)
    await set_context(db, tenant_id=tenant_id)
    row = await db.scalar(
        select(ImportOAuthState).where(
            ImportOAuthState.state_hash == _hash(state), ImportOAuthState.provider == provider
        )
    )
    if row is None or row.expires_at < now():
        return _back(
            provider, import_error="The sign-in took too long or was already used. Try again."
        )
    # The person who started the sign-in, as the state proves; their name goes on the audit entry.
    await set_context(db, tenant_id=tenant_id, user_id=row.user_id)
    await db.delete(row)
    if error or not code:
        return _back(provider, import_error="The sign-in was cancelled.")
    label = str(row.data.get("label") or "")
    try:
        if provider == "zoho_crm":
            dc = zoho.dc_from_callback(accounts_server, location, str(row.data.get("dc") or "in"))
            tokens = await zoho.exchange(code, dc)
            config: dict[str, Any] = {
                "dc": dc,
                "api_domain": zoho.api_domain(tokens.get("api_domain"), dc),
                "access_expires_at": (
                    now() + timedelta(seconds=int(tokens.get("expires_in") or 3600))
                ).isoformat(),
            }
            label = label or f"Zoho CRM ({zoho.DC_NAMES[dc]})"
        else:
            tokens = await hubspot.exchange(code)
            config = {
                "hub_id": str(tokens.get("hub_id") or ""),
                "access_expires_at": (
                    now() + timedelta(seconds=int(tokens.get("expires_in") or 1800))
                ).isoformat(),
            }
            label = label or f"HubSpot {config['hub_id']}".strip()
    except ProviderError as failure:
        return _back(provider, import_error=str(failure)[:200])
    if not tokens.get("refresh_token"):
        return _back(
            provider,
            import_error="The provider did not give Janus lasting access. "
            "Sign in again and allow offline access.",
        )
    conn = PluginConnection(
        tenant_id=tenant_id,
        plugin=provider,
        label=label[:120],
        status="connected",
        credentials_encrypted=cipher()
        .encrypt(json.dumps({"access_token": tokens["access_token"]}).encode())
        .decode(),
        refresh_token_encrypted=cipher().encrypt(str(tokens["refresh_token"]).encode()).decode(),
        config=config,
        created_by=row.user_id,
    )
    db.add(conn)
    await db.flush()
    record(
        db,
        "plugin.connected",
        user_id=row.user_id,
        tenant_id=tenant_id,
        details={"connection_id": conn.id, "plugin": provider},
    )
    return _back(provider, import_connected=str(conn.id))


async def connect_leadsquared(
    db: AsyncSession, actor: Actor, data: schemas.LeadSquaredConnect, ip: str
) -> schemas.ImportConnectionOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    # The keys are checked before the company is locked: the call can take a few seconds.
    try:
        host = leadsquared.check_host(data.host)
        users = await leadsquared.test(host, data.accessKey, data.secretKey)
    except ProviderError as failure:
        raise ApiError("connect_failed", str(failure), 422) from failure
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    conn = PluginConnection(
        tenant_id=tenant_id,
        plugin="leadsquared",
        label=(data.label or f"LeadSquared ({leadsquared.HOSTS.get(host, host)})")[:120],
        status="connected",
        credentials_encrypted=cipher()
        .encrypt(json.dumps({"access_key": data.accessKey, "secret_key": data.secretKey}).encode())
        .decode(),
        config={
            "host": host,
            "users": users,
            **({"opportunity_event": data.opportunityEvent} if data.opportunityEvent else {}),
        },
        created_by=user_id,
        health_checked_at=now(),
    )
    db.add(conn)
    await db.flush()
    record(
        db,
        "plugin.connected",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": conn.id, "plugin": "leadsquared"},
    )
    return _connection_out(conn)


async def fetch(
    db: AsyncSession, actor: Actor, connection_id: int, data: schemas.FetchInput, ip: str
) -> schemas.ImportOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    conn = await _connection(db, tenant_id, connection_id)
    if conn.status == "disconnected":
        raise ApiError("disconnected", "Connect the account again first.", 409)
    running = await db.scalar(
        select(func.count())
        .select_from(DataImport)
        .where(
            DataImport.tenant_id == tenant_id,
            DataImport.connection_id == conn.id,
            DataImport.status.in_(("fetching", "previewing", "importing", "undoing")),
        )
    )
    if running:
        raise ApiError("import_running", "An import from this account is already running.", 409)
    system = system_for_plugin(conn.plugin)
    spec = fields.SYSTEMS[system]
    objects = [o for o in data.objects if o in spec.objects]
    if (
        conn.plugin == "leadsquared"
        and "deals" in objects
        and not (conn.config or {}).get("opportunity_event")
    ):
        raise ApiError(
            "needs_opportunity_type",
            "Add your LeadSquared opportunity type code to import opportunities.",
            422,
        )
    if not objects:
        raise ApiError("invalid_object", "Choose what to import.", 422)
    crm = await _crm(db, actor, data.crmId)
    receipts = await manual_connection(db, tenant_id)
    imp = DataImport(
        tenant_id=tenant_id,
        system=system,
        origin="api",
        connection_id=conn.id,
        crm_id=crm,
        status="fetching",
        file_name=conn.label,
        parts=[{"object": o, "headers": [], "rows": 0, "chunks": 0} for o in objects],
        options={"dedupe": "merge", "defaultOwnerId": "me", "customerStage": "converted"},
        receipt_connection_id=receipts.id,
        created_by=user_id,
    )
    db.add(imp)
    await db.flush()
    record(
        db,
        "import.fetch_started",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"import_id": imp.id, "connection_id": conn.id, "plugin": conn.plugin},
    )
    return await _out(db, imp)


async def disconnect(db: AsyncSession, actor: Actor, connection_id: int, ip: str) -> None:
    """Stops further pulls and asks the provider to forget Janus's sign-in where it can.
    What was imported stays."""
    from janus_api.imports.providers.base import Pull

    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    conn = await _connection(db, tenant_id, connection_id)
    pull = Pull(imp=DataImport(tenant_id=tenant_id, parts=[], cursor={}), conn=conn)
    try:
        if conn.plugin == "zoho_crm":
            await zoho.revoke(pull)
        elif conn.plugin == "hubspot":
            await hubspot.revoke(pull)
    except ProviderError:
        pass  # Revoking is a courtesy; the secrets are removed below either way.
    conn.status = "disconnected"
    conn.credentials_encrypted = None
    conn.refresh_token_encrypted = None
    conn.updated_at = now()
    record(
        db,
        "plugin.disconnected",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": conn.id, "plugin": conn.plugin},
    )
