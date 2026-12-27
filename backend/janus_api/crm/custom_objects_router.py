"""Custom objects, their records and page layouts (crm/custom_objects.py, crm/page_layouts.py).

Defining an object or arranging a layout needs settings:manage, like Custom Fields. Records need
CRM access (leads:read_own) and then what the object allows the person's role, and follow the
asker's field access like every CRM record (`records`, FieldSecureRoute). Definitions and layouts
are the company's settings, read and saved as typed.
"""

import re
from collections.abc import AsyncIterator
from datetime import datetime
from decimal import Decimal
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from janus_api.audit.service import record
from janus_api.auth.schemas import Identifier
from janus_api.auth.service import Actor
from janus_api.core.deps import Db, require
from janus_api.core.errors import ApiError
from janus_api.crm import custom_objects as co
from janus_api.crm import exports, field_security, page_layouts
from janus_api.crm.record_access import ensure_visible

router = APIRouter(prefix="/v1", tags=["CRM custom objects"])
# Included into `router` below the routes it serves.
records = APIRouter(route_class=field_security.FieldSecureRoute)
Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Admin = Annotated[Actor, Depends(require("settings:manage"))]
Key = Annotated[str, Query(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
SortQ = Annotated[str, Query(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
DirQ = Annotated[str, Query(pattern="^(asc|desc)$")]
EXPORT_LIMIT = 20_000


def _key(key: str) -> str:
    if not co.KEY.match(key):
        raise ApiError("not_found", "That record type does not exist.", 404)
    return key


def _given(request: Request) -> dict[str, str]:
    """Field filters from the link: f_<field key>=value."""
    return {
        k.removeprefix("f_"): v[:200]
        for k, v in request.query_params.items()
        if k.startswith("f_") and len(k) <= 42
    }


@router.get("/custom-objects", response_model=list[co.ObjectOut])
async def list_objects(actor: Reader, db: Db) -> list[co.ObjectOut]:
    return await co.list_objects(db, actor)


@router.get("/custom-objects/manage", response_model=list[co.ObjectOut])
async def manage_objects(actor: Admin, db: Db) -> list[co.ObjectOut]:
    return await co.manage_objects(db, actor)


@router.get("/custom-objects/manage/removed", response_model=list[co.RemovedObjectOut])
async def removed_objects(actor: Admin, db: Db) -> list[co.RemovedObjectOut]:
    """Record types an admin removed: hidden from everyone, their records kept."""
    return await co.removed_objects(db, actor)


@router.post("/custom-objects/{key}/restore", response_model=co.ObjectOut)
async def restore_object(key: str, actor: Admin, db: Db) -> co.ObjectOut:
    return await co.restore_object(db, actor, _key(key))


@router.post("/custom-objects/{key}/purge", response_model=dict[str, int])
async def purge_object(key: str, data: co.PurgeIn, actor: Admin, db: Db) -> dict[str, int]:
    """Deletes a removed record type and all its records for good."""
    return {"deletedRecords": await co.purge_object(db, actor, _key(key), data)}


@router.post("/custom-objects", response_model=co.ObjectOut, status_code=201)
async def create_object(data: co.ObjectIn, actor: Admin, db: Db) -> co.ObjectOut:
    return await co.create_object(db, actor, data)


@router.get("/custom-objects/{key}", response_model=co.ObjectOut)
async def get_object(key: str, actor: Reader, db: Db) -> co.ObjectOut:
    obj = await co.get_object(db, actor, _key(key))
    return co.object_out(obj, actor, manage="settings:manage" in actor.permissions)


@router.put("/custom-objects/{key}", response_model=co.ObjectOut)
async def update_object(key: str, data: co.ObjectIn, actor: Admin, db: Db) -> co.ObjectOut:
    return await co.update_object(db, actor, _key(key), data)


@router.delete("/custom-objects/{key}", status_code=204)
async def delete_object(key: str, actor: Admin, db: Db) -> None:
    await co.delete_object(db, actor, _key(key))


@records.get("/custom-objects/{key}/records", response_model=co.RecordPage)
async def list_records(
    key: str,
    request: Request,
    actor: Reader,
    db: Db,
    q: Annotated[str | None, Query(max_length=200)] = None,
    sort: SortQ = "updated",
    dir: DirQ = "desc",
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 25,
) -> co.RecordPage:
    return await co.list_records(
        db,
        actor,
        _key(key),
        q=q,
        given=_given(request),
        sort=sort,
        desc=dir == "desc",
        page=page,
        size=size,
    )


def _cell(field: dict[str, Any], rec: co.RecordOut) -> Any:
    value = rec.values.get(field["key"])
    if value is None:
        return None
    kind = field["type"]
    if kind == "lookup":
        link = rec.links.get(field["key"])
        return link.label if link else None
    if kind == "multiselect":
        return ", ".join(value)
    if kind == "checkbox":
        return "Yes" if value else "No"
    if kind in ("number", "currency"):
        return Decimal(value)
    return value


@records.get("/custom-objects/{key}/records/export")
async def export_records(
    key: str,
    request: Request,
    actor: Reader,
    db: Db,
    q: Annotated[str | None, Query(max_length=200)] = None,
    sort: SortQ = "updated",
    dir: DirQ = "desc",
    format: Annotated[str, Query(pattern="^(csv|xlsx)$")] = "csv",
) -> StreamingResponse:
    """The list as filtered, every row (up to 20,000), as CSV or Excel."""
    hidden = field_security.current().hidden
    obj, rows = await co.all_records(
        db,
        actor,
        _key(key),
        q=q,
        given=_given(request),
        sort=sort,
        desc=dir == "desc",
        limit=EXPORT_LIMIT + 1,
    )
    # One row past the limit says the file was cut, so the page can warn.
    truncated = len(rows) > EXPORT_LIMIT
    rows = rows[:EXPORT_LIMIT]
    # The file reads as the list does for this person: their hidden fields left out, every text
    # with hidden figures scrubbed (crm/field_security).
    unseen = co.unseen(obj)
    columns: list[exports.Column] = [
        (
            f["label"] + (" (₹)" if f["type"] == "currency" else ""),
            partial(_cell, f),
        )
        for f in obj.fields
        if f["key"] not in unseen
    ]
    columns += [
        ("Created", lambda r: r.createdAt),
        ("Created by", lambda r: r.createdBy),
        ("Updated", lambda r: r.updatedAt),
        ("Record ID", lambda r: r.id),
    ]
    columns = field_security.export_columns(columns, hidden)
    record(
        db,
        "crm.exported",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        details={"list": f"custom:{obj.key}", "format": format, "rows": len(rows)},
    )
    if format == "xlsx":
        # A sheet name is at most 31 characters and cannot hold []:*?/\
        sheet = re.sub(r"[\[\]:*?/\\]", " ", obj.plural)[:31].strip() or "Records"
        file = exports._xlsx(columns, rows, sheet)
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        file = exports._csv(columns, rows)
        media = "text/csv; charset=utf-8"
    stamp = datetime.now(exports.IST).strftime("%Y-%m-%d")

    async def body() -> AsyncIterator[bytes]:
        for chunk in exports._chunks(file):
            yield chunk

    headers = {
        "Content-Disposition": f'attachment; filename="janus-{obj.key}-{stamp}.{format}"',
        "X-Export-Rows": str(len(rows)),
    }
    if truncated:
        headers["X-Export-Truncated"] = str(EXPORT_LIMIT)
    return StreamingResponse(body(), media_type=media, headers=headers)


@records.post("/custom-objects/{key}/records", response_model=co.RecordOut, status_code=201)
async def create_record(key: str, data: co.RecordIn, actor: Reader, db: Db) -> co.RecordOut:
    return await co.create_record(db, actor, _key(key), data)


@records.get("/custom-objects/{key}/records/{record_id}", response_model=co.RecordOut)
async def get_record(key: str, record_id: Identifier, actor: Reader, db: Db) -> co.RecordOut:
    return await co.get_record(db, actor, _key(key), record_id)


@records.patch("/custom-objects/{key}/records/{record_id}", response_model=co.RecordOut)
async def update_record(
    key: str, record_id: Identifier, data: co.RecordIn, actor: Reader, db: Db
) -> co.RecordOut:
    return await co.update_record(db, actor, _key(key), record_id, data)


@records.delete("/custom-objects/{key}/records/{record_id}", status_code=204)
async def delete_record(key: str, record_id: Identifier, actor: Reader, db: Db) -> None:
    await co.delete_record(db, actor, _key(key), record_id)


@records.get("/custom-records/related/{kind}/{target_id}", response_model=list[co.RelatedGroup])
async def related_records(
    kind: str, target_id: Identifier, actor: Reader, db: Db
) -> list[co.RelatedGroup]:
    """Custom records linked to a lead, deal, customer or custom record the person may see."""
    if kind in ("lead", "deal", "customer"):
        await ensure_visible(db, actor, kind, target_id)
    elif kind == "record":
        await co.visible_record(db, actor, target_id)
    else:
        raise ApiError("not_found", "Record not found.", 404)
    return await co.related(db, actor, kind, target_id)


@records.get("/custom-records/search", response_model=list[dict[str, str]])
async def search_targets(
    actor: Reader,
    db: Db,
    target: Annotated[str, Query(pattern="^(lead|deal|customer|contact|object)$")],
    object: Key | None = None,
    q: Annotated[str, Query(max_length=100)] = "",
) -> list[dict[str, str]]:
    return await co.search_targets(db, actor, target, object, q)


router.include_router(records)


@router.get("/page-layouts/{record_type}", response_model=page_layouts.LayoutOut)
async def get_layout(record_type: str, actor: Reader, db: Db) -> page_layouts.LayoutOut:
    return await page_layouts.get_layout(db, actor, _type(record_type))


@router.put("/page-layouts/{record_type}", response_model=page_layouts.LayoutOut)
async def save_layout(
    record_type: str, data: page_layouts.LayoutIn, actor: Admin, db: Db
) -> page_layouts.LayoutOut:
    return await page_layouts.save_layout(db, actor, _type(record_type), data)


@router.delete("/page-layouts/{record_type}", response_model=page_layouts.LayoutOut)
async def reset_layout(record_type: str, actor: Admin, db: Db) -> page_layouts.LayoutOut:
    return await page_layouts.reset_layout(db, actor, _type(record_type))


def _type(record_type: str) -> str:
    if not re.match(r"^(lead|deal|customer|object-[a-z][a-z0-9_]{0,39})$", record_type):
        raise ApiError("not_found", "That record type does not exist.", 404)
    return record_type
