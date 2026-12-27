"""Custom objects: record types a company defines for itself ("Site visit", "Machine", "Shipment").

An admin sets the name, icon, fields and who may do what; every object's records live in one
table, their values in JSONB checked here against the object's fields. A lookup field links a
record to a lead, deal, customer or another custom record; each link is also kept in
crm_custom_record_links, so the linked page lists its related records and a linked record cannot be
deleted from under the records that point at it.

Field types build on the custom fields leads, customers and deals already have
(crm/custom_fields.py: text, number, date, select, multiselect, email, phone, url, with the
same checks) and add long text, currency (INR), checkbox and lookup.

Records follow the asker's field access (crm/field_security.py) like every CRM record: their
text reads with hidden figures scrubbed on every screen, search and export, and a field keyed like
a hidden one ("phone", "email", "amount") is left out of what they get (`unseen`), cannot be
searched, filtered or sorted by, and keeps its value when they save. Other number and currency
fields are the company's own figures, not a deal's value, and stay.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    and_,
    cast,
    delete,
    false,
    func,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, array
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core.db import Base
from janus_api.core.errors import ApiError
from janus_api.core.phones import phone_like
from janus_api.core.security import now
from janus_api.crm.custom_fields import EMAIL, _options
from janus_api.crm.field_security import (
    contact_label,
    current,
    fields_of,
    kept_text,
    refuse,
    searchable,
    text_like,
)
from janus_api.crm.models import Contact, Deal, Lead

# ---------------------------------------------------------------------------
# Tables (migration 0390)
# ---------------------------------------------------------------------------


class CustomObject(Base):
    __tablename__ = "crm_custom_objects"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    key: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(60))
    plural: Mapped[str] = mapped_column(String(60))
    icon: Mapped[str] = mapped_column(String(30), default="box")
    description: Mapped[str] = mapped_column(String(300), default="")
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    primary_field: Mapped[str] = mapped_column(String(40))
    role_access: Mapped[dict[str, list[str]]] = mapped_column(JSONB, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CustomRecord(Base):
    __tablename__ = "crm_custom_records"
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    object_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(300), default="")
    values: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Why the record needs someone to look at it, e.g. a required link whose record was deleted
    # (migration 0530). Cleared when the record is next saved.
    attention: Mapped[str | None] = mapped_column(String(300))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CustomRecordLink(Base):
    __tablename__ = "crm_custom_record_links"
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    record_id: Mapped[int] = mapped_column(BigInteger)
    field_key: Mapped[str] = mapped_column(String(40))
    target_type: Mapped[str] = mapped_column(String(10))
    target_id: Mapped[int] = mapped_column(BigInteger)


# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------

FieldType = Literal[
    "text",
    "longtext",
    "number",
    "currency",
    "date",
    "select",
    "multiselect",
    "checkbox",
    "phone",
    "email",
    "url",
    "lookup",
]
LookupTarget = Literal["lead", "deal", "customer", "contact", "object"]
Action = Literal["view", "create", "edit", "delete"]
ACTIONS: tuple[str, ...] = ("view", "create", "edit", "delete")
ICONS = (
    "box",
    "truck",
    "wrench",
    "map-pin",
    "clipboard",
    "calendar",
    "factory",
    "file",
    "package",
    "star",
    "building",
    "car",
)
# A record's name in lists and links comes from one of these.
PRIMARY_TYPES = {"text", "number", "currency", "date", "select", "phone", "email", "url"}
KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_OBJECTS = 50
MAX_FIELDS = 60
LINK_TYPES = {"lead": "lead", "deal": "deal", "customer": "customer", "contact": "customer"}


class LookupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: LookupTarget
    # For target "object": which custom object's records it links to.
    objectKey: str | None = Field(default=None, max_length=40)


class FieldIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=60)
    type: FieldType
    required: bool = False
    options: list[str] | None = None
    lookup: LookupIn | None = None
    help: str = Field(default="", max_length=200)


class ObjectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    plural: str = Field(min_length=1, max_length=60)
    icon: str = "box"
    description: str = Field(default="", max_length=300)
    fields: list[FieldIn] = Field(min_length=1, max_length=MAX_FIELDS)
    primaryField: str = Field(min_length=1, max_length=40)
    # Role name → what that role may do. A role left out gets the default (see access_of).
    roleAccess: dict[str, list[Action]] = Field(default_factory=dict)


class ObjectOut(BaseModel):
    id: str
    key: str
    name: str
    plural: str
    icon: str
    description: str
    fields: list[dict[str, Any]]
    primaryField: str
    # What the person asking may do with this object's records.
    access: list[str]
    # Only for those who manage settings.
    roleAccess: dict[str, list[str]] | None = None
    records: int | None = None
    createdAt: datetime
    updatedAt: datetime


class RecordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: dict[str, Any] = Field(default_factory=dict)


class LinkOut(BaseModel):
    type: str
    id: str
    label: str
    # False when the linked record was removed or this person may not see it.
    visible: bool
    objectKey: str | None = None


class RecordOut(BaseModel):
    id: str
    objectKey: str
    title: str
    values: dict[str, Any]
    links: dict[str, LinkOut] = {}
    attention: str | None = None
    createdBy: str | None = None
    updatedBy: str | None = None
    createdAt: datetime
    updatedAt: datetime


class RecordPage(BaseModel):
    items: list[RecordOut]
    total: int
    page: int
    size: int


class RelatedGroup(BaseModel):
    objectKey: str
    objectName: str
    objectPlural: str
    icon: str
    fieldKey: str
    fieldLabel: str
    total: int
    records: list[dict[str, str]]
    canCreate: bool


def slug(text: str) -> str:
    """A key from a name: "Site visit" → "site_visit"."""
    out = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40]
    if not out or not out[0].isalpha():
        out = ("x_" + out)[:40].rstrip("_") or "x"
    return out


def _clean(text: str) -> str:
    return " ".join(text.split())


async def _role_names(db: AsyncSession, tenant_id: int) -> set[str]:
    from janus_api.org.models import Role

    rows = await db.scalars(
        select(Role.name).where((Role.tenant_id.is_(None)) | (Role.tenant_id == tenant_id))
    )
    return set(rows.all())


async def _checked_definition(
    db: AsyncSession, tenant_id: int, data: ObjectIn, existing: CustomObject | None
) -> tuple[list[dict[str, Any]], str, dict[str, list[str]]]:
    """The fields, primary field and role access as stored, or a plain reason they are refused."""
    if data.icon not in ICONS:
        raise ApiError("invalid_icon", "Pick one of the icons offered.", 422)
    keys: set[str] = set()
    labels: set[str] = set()
    before = {f["key"]: f for f in (existing.fields if existing else [])}
    fields: list[dict[str, Any]] = []
    for item in data.fields:
        key, label = item.key.strip(), _clean(item.label)
        if not KEY.match(key):
            raise ApiError(
                "invalid_field_key",
                f"{label}: a field key uses small letters, digits and _ and starts with a letter.",
                422,
            )
        if not label:
            raise ApiError("invalid_field", "Every field needs a name.", 422)
        if key in keys or label.lower() in labels:
            raise ApiError("duplicate_field", f"There are two fields called {label}.", 422)
        keys.add(key)
        labels.add(label.lower())
        out: dict[str, Any] = {
            "key": key,
            "label": label,
            "type": item.type,
            "required": item.required,
            "help": _clean(item.help),
        }
        if item.type in ("select", "multiselect"):
            options = _options(item.options or [])
            if not options:
                raise ApiError("options_required", f"Add at least one choice for {label}.", 422)
            out["options"] = options
        if item.type == "lookup":
            if item.lookup is None:
                raise ApiError("lookup_required", f"Say what {label} links to.", 422)
            target = item.lookup.target
            if target == "object":
                okey = (item.lookup.objectKey or "").strip()
                if existing is None or okey != existing.key:
                    found = await db.scalar(
                        select(CustomObject.id).where(
                            CustomObject.tenant_id == tenant_id,
                            CustomObject.key == okey,
                            CustomObject.active.is_(True),
                        )
                    )
                    if found is None:
                        raise ApiError(
                            "lookup_object_missing", f"{label} links to a missing object.", 422
                        )
                out["lookup"] = {"target": "object", "objectKey": okey}
            else:
                out["lookup"] = {"target": LINK_TYPES[target]}
        old = before.get(key)
        if old is not None and (
            old["type"] != out["type"] or old.get("lookup") != out.get("lookup")
        ):
            raise ApiError(
                "field_type_locked",
                f"{label} already holds values, so its type stays. Add a new field instead.",
                422,
            )
        fields.append(out)
    primary = next((f for f in fields if f["key"] == data.primaryField), None)
    if primary is None:
        raise ApiError("invalid_primary", "Pick which field names each record.", 422)
    if primary["type"] not in PRIMARY_TYPES:
        raise ApiError(
            "invalid_primary",
            "The field that names a record must be text, a number, a date, a choice, a phone, "
            "an email or a web address.",
            422,
        )
    primary["required"] = True
    roles = await _role_names(db, tenant_id)
    access: dict[str, list[str]] = {}
    for role, granted in data.roleAccess.items():
        if role not in roles:
            raise ApiError("invalid_role", f"There is no role called {role}.", 422)
        wanted = set(granted)
        if wanted - {"view"}:
            wanted.add("view")  # doing anything with a record starts with seeing it
        access[role] = [a for a in ACTIONS if a in wanted]
    return fields, primary["key"], access


def access_of(obj: CustomObject, actor: Actor) -> set[str]:
    """What this person may do with the object's records. Those who manage settings may do all;
    a role the admin set decides for itself; any other role sees records if it reads the CRM and
    adds and edits them if it changes leads. Deleting is given role by role."""
    perms = set(actor.permissions)
    if "leads:read_own" not in perms:
        return set()
    if "settings:manage" in perms:
        return set(ACTIONS)
    granted = (obj.role_access or {}).get(actor.role)
    if granted is not None:
        return {a for a in granted if a in ACTIONS}
    return {"view", "create", "edit"} if "leads:write" in perms else {"view"}


def object_out(
    obj: CustomObject, actor: Actor, *, manage: bool = False, records: int | None = None
) -> ObjectOut:
    return ObjectOut(
        id=str(obj.id),
        key=obj.key,
        name=obj.name,
        plural=obj.plural,
        icon=obj.icon,
        description=obj.description,
        fields=obj.fields,
        primaryField=obj.primary_field,
        access=[a for a in ACTIONS if a in access_of(obj, actor)],
        roleAccess=obj.role_access if manage else None,
        records=records,
        createdAt=obj.created_at,
        updatedAt=obj.updated_at,
    )


async def list_objects(db: AsyncSession, actor: Actor) -> list[ObjectOut]:
    """The objects this person may see, for the menu and the record pages."""
    rows = await db.scalars(
        select(CustomObject)
        .where(CustomObject.tenant_id == actor.session.tenant_id, CustomObject.active.is_(True))
        .order_by(CustomObject.name)
    )
    return [object_out(o, actor) for o in rows.all() if "view" in access_of(o, actor)]


async def manage_objects(db: AsyncSession, actor: Actor) -> list[ObjectOut]:
    tenant_id = actor.session.tenant_id
    counts: dict[int, int] = dict(
        (
            await db.execute(
                select(CustomRecord.object_id, func.count())
                .where(CustomRecord.tenant_id == tenant_id)
                .group_by(CustomRecord.object_id)
            )
        )
        .tuples()
        .all()
    )
    rows = await db.scalars(
        select(CustomObject)
        .where(CustomObject.tenant_id == tenant_id, CustomObject.active.is_(True))
        .order_by(CustomObject.name)
    )
    return [object_out(o, actor, manage=True, records=int(counts.get(o.id, 0))) for o in rows.all()]


async def get_object(db: AsyncSession, actor: Actor, key: str, need: str = "view") -> CustomObject:
    """The active object by key, if this person may `need` with it (else not found / forbidden)."""
    obj = await db.scalar(
        select(CustomObject).where(
            CustomObject.tenant_id == actor.session.tenant_id,
            CustomObject.key == key,
            CustomObject.active.is_(True),
        )
    )
    allowed = access_of(obj, actor) if obj else set()
    if obj is None or "view" not in allowed:
        raise ApiError("not_found", "That record type does not exist.", 404)
    if need not in allowed:
        raise ApiError("forbidden", f"You cannot {need} {obj.plural.lower()}.", 403)
    return obj


async def create_object(db: AsyncSession, actor: Actor, data: ObjectIn) -> ObjectOut:
    tenant_id = actor.session.tenant_id
    total = await db.scalar(
        select(func.count()).where(
            CustomObject.tenant_id == tenant_id, CustomObject.active.is_(True)
        )
    )
    if int(total or 0) >= MAX_OBJECTS:
        raise ApiError("too_many_objects", f"A company can have up to {MAX_OBJECTS}.", 422)
    name = _clean(data.name)
    taken = set(
        (
            await db.scalars(select(CustomObject.key).where(CustomObject.tenant_id == tenant_id))
        ).all()
    )
    same_name = await db.scalar(
        select(CustomObject.id).where(
            CustomObject.tenant_id == tenant_id,
            func.lower(CustomObject.name) == name.lower(),
            CustomObject.active.is_(True),
        )
    )
    if same_name is not None:
        raise ApiError("duplicate_object", f"There is already a record type called {name}.", 409)
    taken.add("manage")  # a path of its own (/custom-objects/manage and /manage/removed)
    base = slug(name)
    key, n = base, 2
    while key in taken:
        key = f"{base[:36]}_{n}"
        n += 1
    fields, primary, access = await _checked_definition(db, tenant_id, data, None)
    obj = CustomObject(
        tenant_id=tenant_id,
        key=key,
        name=name,
        plural=_clean(data.plural),
        icon=data.icon,
        description=_clean(data.description),
        fields=fields,
        primary_field=primary,
        role_access=access,
        created_by=actor.user.id,
    )
    db.add(obj)
    await db.flush()
    await db.refresh(obj)
    record(
        db,
        "crm.custom_object.created",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"object": key, "name": name, "fields": len(fields)},
    )
    return object_out(obj, actor, manage=True, records=0)


async def update_object(db: AsyncSession, actor: Actor, key: str, data: ObjectIn) -> ObjectOut:
    obj = await get_object(db, actor, key)
    fields, primary, access = await _checked_definition(db, actor.session.tenant_id, data, obj)
    removed = sorted({f["key"] for f in obj.fields} - {f["key"] for f in fields})
    obj.name = _clean(data.name)
    obj.plural = _clean(data.plural)
    obj.icon = data.icon
    obj.description = _clean(data.description)
    obj.fields = fields
    obj.primary_field = primary
    obj.role_access = access
    obj.updated_at = now()
    if removed:
        # A removed lookup field no longer links anything.
        await db.execute(
            delete(CustomRecordLink).where(
                CustomRecordLink.tenant_id == obj.tenant_id,
                CustomRecordLink.field_key.in_(removed),
                CustomRecordLink.record_id.in_(
                    select(CustomRecord.id).where(
                        CustomRecord.tenant_id == obj.tenant_id,
                        CustomRecord.object_id == obj.id,
                    )
                ),
            )
        )
    await db.flush()
    await db.refresh(obj)
    record(
        db,
        "crm.custom_object.updated",
        user_id=actor.user.id,
        tenant_id=obj.tenant_id,
        details={
            "object": obj.key,
            "fields": len(fields),
            "removed_fields": ", ".join(removed),
            "roles_set": ", ".join(sorted(access)),
        },
    )
    return object_out(obj, actor, manage=True)


async def delete_object(db: AsyncSession, actor: Actor, key: str) -> None:
    obj = await get_object(db, actor, key)
    others = (
        await db.scalars(
            select(CustomObject).where(
                CustomObject.tenant_id == obj.tenant_id,
                CustomObject.active.is_(True),
                CustomObject.id != obj.id,
            )
        )
    ).all()
    using = [
        o.name
        for o in others
        if any((f.get("lookup") or {}).get("objectKey") == obj.key for f in o.fields)
    ]
    if using:
        raise ApiError(
            "object_in_use",
            f"{', '.join(using)} links to {obj.plural}. Remove that field first.",
            409,
        )
    obj.active = False
    obj.updated_at = now()
    await db.flush()
    record(
        db,
        "crm.custom_object.removed",
        user_id=actor.user.id,
        tenant_id=obj.tenant_id,
        details={"object": obj.key, "name": obj.name},
    )


# ---------------------------------------------------------------------------
# Removed record types: restore, or delete for good
# ---------------------------------------------------------------------------


class RemovedObjectOut(BaseModel):
    key: str
    name: str
    plural: str
    icon: str
    description: str
    records: int
    removedAt: datetime
    # Other record types (active or removed) whose lookup fields point at this one; while any do,
    # it cannot be deleted for good.
    linkedBy: list[str]


class PurgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The record type's plural name, typed again, so it is not deleted by a slip.
    confirm: str = Field(max_length=60)


async def _removed(db: AsyncSession, tenant_id: int, key: str) -> CustomObject:
    obj = await db.scalar(
        select(CustomObject).where(
            CustomObject.tenant_id == tenant_id,
            CustomObject.key == key,
            CustomObject.active.is_(False),
        )
    )
    if obj is None:
        raise ApiError("not_found", "There is no removed record type by that name.", 404)
    return obj


async def _linked_by(db: AsyncSession, obj: CustomObject) -> list[str]:
    """Names of the other record types, active or removed, with a lookup field to this one."""
    others = (
        await db.scalars(
            select(CustomObject).where(
                CustomObject.tenant_id == obj.tenant_id, CustomObject.id != obj.id
            )
        )
    ).all()
    return sorted(
        o.plural + ("" if o.active else " (removed)")
        for o in others
        if any((f.get("lookup") or {}).get("objectKey") == obj.key for f in o.fields)
    )


async def removed_objects(db: AsyncSession, actor: Actor) -> list[RemovedObjectOut]:
    tenant_id = actor.session.tenant_id
    rows = (
        await db.scalars(
            select(CustomObject)
            .where(CustomObject.tenant_id == tenant_id, CustomObject.active.is_(False))
            .order_by(CustomObject.updated_at.desc())
        )
    ).all()
    if not rows:
        return []
    counts: dict[int, int] = dict(
        (
            await db.execute(
                select(CustomRecord.object_id, func.count())
                .where(
                    CustomRecord.tenant_id == tenant_id,
                    CustomRecord.object_id.in_([o.id for o in rows]),
                )
                .group_by(CustomRecord.object_id)
            )
        )
        .tuples()
        .all()
    )
    return [
        RemovedObjectOut(
            key=o.key,
            name=o.name,
            plural=o.plural,
            icon=o.icon,
            description=o.description,
            records=int(counts.get(o.id, 0)),
            removedAt=o.updated_at,
            linkedBy=await _linked_by(db, o),
        )
        for o in rows
    ]


async def _count_records(db: AsyncSession, obj: CustomObject) -> int:
    return int(
        await db.scalar(
            select(func.count()).where(
                CustomRecord.tenant_id == obj.tenant_id, CustomRecord.object_id == obj.id
            )
        )
        or 0
    )


async def restore_object(db: AsyncSession, actor: Actor, key: str) -> ObjectOut:
    """Brings a removed record type back with its records, as they were when it was removed."""
    tenant_id = actor.session.tenant_id
    obj = await _removed(db, tenant_id, key)
    active = int(
        await db.scalar(
            select(func.count()).where(
                CustomObject.tenant_id == tenant_id, CustomObject.active.is_(True)
            )
        )
        or 0
    )
    if active >= MAX_OBJECTS:
        raise ApiError("too_many_objects", f"A company can have up to {MAX_OBJECTS}.", 422)
    same_name = await db.scalar(
        select(CustomObject.id).where(
            CustomObject.tenant_id == tenant_id,
            func.lower(CustomObject.name) == obj.name.lower(),
            CustomObject.active.is_(True),
        )
    )
    if same_name is not None:
        raise ApiError(
            "duplicate_object",
            f"There is already a record type called {obj.name}. Rename that one first.",
            409,
        )
    obj.active = True
    obj.updated_at = now()
    await db.flush()
    await db.refresh(obj)
    records = await _count_records(db, obj)
    record(
        db,
        "crm.custom_object.restored",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"object": obj.key, "name": obj.name, "records": records},
    )
    return object_out(obj, actor, manage=True, records=records)


async def purge_object(db: AsyncSession, actor: Actor, key: str, data: PurgeIn) -> int:
    """Deletes a removed record type for good, with every one of its records and their links.
    Refused while another record type, or a record of one, still links to it."""
    from janus_api.crm.page_layouts import PageLayout

    tenant_id = actor.session.tenant_id
    obj = await _removed(db, tenant_id, key)
    if _clean(data.confirm).lower() != obj.plural.lower():
        raise ApiError(
            "confirm_required", f"Type {obj.plural} to delete it and its records for good.", 422
        )
    using = await _linked_by(db, obj)
    if using:
        raise ApiError(
            "object_in_use",
            f"{', '.join(using)} links to {obj.plural}. Remove that field first.",
            409,
        )
    own = select(CustomRecord.id).where(
        CustomRecord.tenant_id == tenant_id, CustomRecord.object_id == obj.id
    )
    pointed_at = int(
        await db.scalar(
            select(func.count()).where(
                CustomRecordLink.tenant_id == tenant_id,
                CustomRecordLink.target_type == "record",
                CustomRecordLink.target_id.in_(own),
                CustomRecordLink.record_id.not_in(own),
            )
        )
        or 0
    )
    if pointed_at:
        raise ApiError(
            "object_in_use",
            f"{pointed_at} record{'s' if pointed_at > 1 else ''} of other types still "
            f"link{'' if pointed_at > 1 else 's'} to {obj.plural}. Remove those links first.",
            409,
        )
    records = await _count_records(db, obj)
    # Links between this type's own records go with them; its outgoing links cascade.
    await db.execute(
        delete(CustomRecordLink).where(
            CustomRecordLink.tenant_id == tenant_id,
            CustomRecordLink.target_type == "record",
            CustomRecordLink.target_id.in_(own),
        )
    )
    await db.execute(
        delete(PageLayout).where(
            PageLayout.tenant_id == tenant_id, PageLayout.record_type == f"object-{obj.key}"
        )
    )
    await db.execute(
        delete(CustomRecord).where(
            CustomRecord.tenant_id == tenant_id, CustomRecord.object_id == obj.id
        )
    )
    await db.delete(obj)
    await db.flush()
    record(
        db,
        "crm.custom_object.deleted",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"object": obj.key, "name": obj.name, "records": records},
    )
    return records


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


def _number(field: dict[str, Any], raw: Any) -> str:
    label = field["label"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str, Decimal)):
        raise ApiError("invalid_value", f"{label} takes a number.", 422)
    try:
        value = Decimal(str(raw).replace(",", "").strip())
    except InvalidOperation:
        raise ApiError("invalid_value", f"{label} takes a number.", 422) from None
    if not value.is_finite() or abs(value) >= Decimal("1e15"):
        raise ApiError("invalid_value", f"{label} takes a number.", 422)
    if field["type"] == "currency":
        return format(value.quantize(Decimal("0.01")), "f")
    text = format(value.normalize(), "f")
    return text


def check_value(field: dict[str, Any], raw: Any) -> Any:
    """The value as stored for this field, None when empty, or a plain reason it is refused."""
    kind, label = field["type"], field["label"]
    if isinstance(raw, str) and kind != "longtext":
        raw = _clean(raw)
    if raw is None or raw == "" or raw == []:
        if kind == "checkbox":
            raw = False
        else:
            if field.get("required"):
                raise ApiError("value_required", f"{label} cannot be left empty.", 422)
            return None
    if kind == "checkbox":
        if not isinstance(raw, bool):
            raise ApiError("invalid_value", f"{label} is ticked or not.", 422)
        if field.get("required") and not raw:
            raise ApiError("value_required", f"{label} must be ticked.", 422)
        return raw
    if kind in ("number", "currency"):
        return _number(field, raw)
    if kind == "lookup":
        text = str(raw).strip() if isinstance(raw, (int, str)) and not isinstance(raw, bool) else ""
        if not text.isdigit() or not 0 < int(text) < 2**63:
            raise ApiError("invalid_value", f"Pick a record for {label}.", 422)
        return str(int(text))
    if kind == "multiselect":
        items = raw if isinstance(raw, list) else None
        if items is None or not all(isinstance(i, str) for i in items):
            raise ApiError("invalid_value", f"Choose from {label}'s choices.", 422)
        picked = list(dict.fromkeys(_clean(i) for i in items if _clean(i)))
        if any(p not in field.get("options", []) for p in picked):
            raise ApiError("invalid_value", f"Choose from {label}'s choices.", 422)
        if not picked and field.get("required"):
            raise ApiError("value_required", f"{label} cannot be left empty.", 422)
        return picked or None
    if not isinstance(raw, str):
        raise ApiError("invalid_value", f"{label} takes text.", 422)
    if kind == "longtext":
        text = raw.strip()
        if not text:
            if field.get("required"):
                raise ApiError("value_required", f"{label} cannot be left empty.", 422)
            return None
        if len(text) > 5000:
            raise ApiError("invalid_value", f"{label} can be up to 5,000 characters.", 422)
        return text
    if kind == "date":
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            raise ApiError("invalid_value", f"{label} takes a date.", 422) from None
    if kind == "select":
        if raw not in field.get("options", []):
            raise ApiError("invalid_value", f"Choose one of {label}'s choices.", 422)
        return raw
    if kind == "email":
        if len(raw) > 320 or not EMAIL.match(raw):
            raise ApiError("invalid_value", f"{label} takes an email address.", 422)
        return raw.lower()
    if kind == "url":
        if len(raw) > 2000 or not raw.startswith(("http://", "https://")):
            raise ApiError(
                "invalid_value", f"{label} takes a web address starting with https://.", 422
            )
        return raw
    if kind == "phone":
        if len(raw) > 20 or sum(c.isdigit() for c in raw) < 6 or re.search(r"[^\d+\-() ]", raw):
            raise ApiError("invalid_value", f"{label} takes a phone number.", 422)
        return raw
    if len(raw) > 500:
        raise ApiError("invalid_value", f"{label} can be up to 500 characters.", 422)
    return raw


def check_values(obj: CustomObject, values: dict[str, Any]) -> dict[str, Any]:
    """Every field's value checked; fields the object does not have are refused."""
    known = {f["key"]: f for f in obj.fields}
    unknown = sorted(set(values) - set(known))
    if unknown:
        raise ApiError("unknown_field", f"{obj.name} has no field {unknown[0]}.", 422)
    out: dict[str, Any] = {}
    for key, field in known.items():
        value = check_value(field, values.get(key))
        if value is not None:
            out[key] = value
    return out


def title_of(obj: CustomObject, values: dict[str, Any]) -> str:
    value = values.get(obj.primary_field)
    return str(value)[:300] if value is not None else ""


def unseen(obj: CustomObject) -> set[str]:
    """The object's fields hidden from the asker: those keyed like a field their role hides, as
    every response leaves such keys out (field_security.redact_keys)."""
    hidden = current().hidden
    return {f["key"] for f in obj.fields if hidden & set(fields_of(f["key"]))} if hidden else set()


def shown_title(obj: CustomObject, record_id: int, title: str) -> str:
    """A record's name in links and pickers: its primary field, or "Site visit 12" when it has
    none or the asker may not see that field."""
    return title if title and obj.primary_field not in unseen(obj) else f"{obj.name} {record_id}"


# ---------------------------------------------------------------------------
# Lookups: who a person may link to, and the names of what is linked
# ---------------------------------------------------------------------------


@dataclass
class Target:
    type: str  # lead, deal, customer or record
    object_key: str | None = None


def target_of(field: dict[str, Any]) -> Target:
    lookup = field.get("lookup") or {}
    if lookup.get("target") == "object":
        return Target("record", lookup.get("objectKey"))
    return Target(lookup.get("target", "lead"))


async def _labels(
    db: AsyncSession, actor: Actor, target: Target, ids: set[int]
) -> dict[int, tuple[str, str | None]]:
    """Names of the records of one kind this person may see, by id (with the object's key)."""
    if not ids:
        return {}
    from janus_api.crm import crm_access, deals
    from janus_api.crm.service import contact_seen

    tenant_id = actor.session.tenant_id
    if target.type == "lead":
        scope = await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions)
        rows = await db.execute(
            select(Lead.id, Contact.name, Contact.phone_e164, Contact.company)
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(*scope.leads(), Lead.id.in_(ids))
        )
        return {
            int(i): (f"{contact_label(n, p, None, f'Lead #{i}')}{f' · {c}' if c else ''}", None)
            for i, n, p, c in rows
        }
    if target.type == "deal":
        query = (await deals.query_for(db, actor)).where(Deal.id.in_(ids))
        return {int(d.id): (d.name, None) for d, *_ in (await db.execute(query)).all()}
    if target.type == "customer":
        seen = await contact_seen(db, tenant_id, actor.user.id, actor.permissions)
        rows = await db.execute(
            select(Contact.id, Contact.name, Contact.phone_e164).where(
                Contact.tenant_id == tenant_id, Contact.id.in_(ids), seen
            )
        )
        return {int(i): (contact_label(n, p, None, f"Customer #{i}"), None) for i, n, p in rows}
    rows = await db.execute(
        select(CustomRecord.id, CustomRecord.title, CustomObject)
        .join(
            CustomObject,
            (CustomObject.id == CustomRecord.object_id)
            & (CustomObject.tenant_id == CustomRecord.tenant_id),
        )
        .where(
            CustomRecord.tenant_id == tenant_id,
            CustomRecord.id.in_(ids),
            CustomObject.active.is_(True),
        )
    )
    return {
        int(i): (shown_title(o, i, t), o.key)
        for i, t, o in rows
        if "view" in access_of(o, actor)
        and (target.object_key is None or o.key == target.object_key)
    }


async def _check_links(
    db: AsyncSession,
    actor: Actor,
    obj: CustomObject,
    values: dict[str, Any],
    before: dict[str, Any],
) -> None:
    """Every new or changed lookup must point at a record this person may see, of the right kind."""
    for field in obj.fields:
        if field["type"] != "lookup" or field["key"] not in values:
            continue
        value = values[field["key"]]
        if before.get(field["key"]) == value:
            continue  # unchanged: kept even if its owner moved on
        target = target_of(field)
        found = await _labels(db, actor, target, {int(value)})
        if int(value) not in found:
            raise ApiError(
                "invalid_link", f"{field['label']}: that record is missing or not yours.", 422
            )


async def _save_links(db: AsyncSession, obj: CustomObject, rec: CustomRecord) -> None:
    await db.execute(
        delete(CustomRecordLink).where(
            CustomRecordLink.tenant_id == rec.tenant_id, CustomRecordLink.record_id == rec.id
        )
    )
    for field in obj.fields:
        value = rec.values.get(field["key"])
        if field["type"] == "lookup" and value is not None:
            db.add(
                CustomRecordLink(
                    tenant_id=rec.tenant_id,
                    record_id=rec.id,
                    field_key=field["key"],
                    target_type=target_of(field).type,
                    target_id=int(value),
                )
            )


async def _outputs(
    db: AsyncSession, actor: Actor, obj: CustomObject, rows: list[CustomRecord]
) -> list[RecordOut]:
    lookups = [f for f in obj.fields if f["type"] == "lookup"]
    names: dict[tuple[str, str | None], dict[int, tuple[str, str | None]]] = {}
    for field in lookups:
        target = target_of(field)
        ids = {int(r.values[field["key"]]) for r in rows if r.values.get(field["key"])}
        key = (target.type, target.object_key)
        names.setdefault(key, {}).update(await _labels(db, actor, target, ids))
    titled = obj.primary_field not in unseen(obj)
    people_ids = {i for r in rows for i in (r.created_by, r.updated_by) if i}
    people: dict[int, str] = (
        dict(
            (await db.execute(select(User.id, User.name).where(User.id.in_(people_ids))))
            .tuples()
            .all()
        )
        if people_ids
        else {}
    )
    out = []
    for r in rows:
        links: dict[str, LinkOut] = {}
        for field in lookups:
            value = r.values.get(field["key"])
            if not value:
                continue
            target = target_of(field)
            hit = names.get((target.type, target.object_key), {}).get(int(value))
            links[field["key"]] = LinkOut(
                type=target.type,
                id=str(value),
                label=hit[0] if hit else "Not available",
                visible=hit is not None,
                objectKey=target.object_key,
            )
        out.append(
            RecordOut(
                id=str(r.id),
                objectKey=obj.key,
                title=r.title if titled else "",
                values=r.values,
                links=links,
                attention=r.attention,
                createdBy=people.get(r.created_by) if r.created_by else None,
                updatedBy=people.get(r.updated_by) if r.updated_by else None,
                createdAt=r.created_at,
                updatedAt=r.updated_at,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

SORTS = {"title", "created", "updated"}


def _filters(obj: CustomObject, q: str | None, given: dict[str, str]) -> list[Any]:
    f: list[Any] = [CustomRecord.tenant_id == obj.tenant_id, CustomRecord.object_id == obj.id]
    hide = unseen(obj)
    if q:
        like = f"%{q.strip()}%"
        values: Any = CustomRecord.values
        if hide:
            values = values.op("-", return_type=JSONB)(cast(array(sorted(hide)), ARRAY(Text)))
        found = [text_like(cast(values, String), like)]
        if obj.primary_field not in hide:
            found.append(text_like(CustomRecord.title, like))
        f.append(or_(*found))
    fields = {x["key"]: x for x in obj.fields}
    for key, raw in given.items():
        field = fields.get(key)
        if field is None:
            raise ApiError("unknown_field", f"{obj.name} has no field {key}.", 422)
        value = raw.strip()
        if not value or key in hide:
            continue
        kind = field["type"]
        if kind == "checkbox":
            f.append(CustomRecord.values.contains({key: value == "true"}))
        elif kind == "multiselect":
            f.append(CustomRecord.values.contains({key: [value]}))
        elif kind in ("select", "date", "lookup"):
            f.append(CustomRecord.values.contains({key: value}))
        elif kind in ("number", "currency"):
            f.append(CustomRecord.values.contains({key: _number(field, value)}))
        else:
            f.append(text_like(CustomRecord.values[key].astext, f"%{value}%"))
    return f


def _order(obj: CustomObject, sort: str, desc: bool) -> list[Any]:
    fields = {x["key"]: x for x in obj.fields}
    if sort in unseen(obj) or (sort == "title" and obj.primary_field in unseen(obj)):
        sort = "updated"  # its order would tell what the asker may not see
    if sort == "title":
        col: Any = func.lower(CustomRecord.title)
    elif sort == "created":
        col = CustomRecord.created_at
    elif sort == "updated":
        col = CustomRecord.updated_at
    elif sort in fields:
        kind = fields[sort]["type"]
        text = CustomRecord.values[sort].astext
        if kind in ("number", "currency"):
            col = cast(text, Numeric)
        elif kind == "lookup":
            col = cast(text, BigInteger)
        else:
            col = func.lower(text)
    else:
        raise ApiError("invalid_sort", "That column cannot be sorted.", 422)
    first = col.desc().nulls_last() if desc else col.asc().nulls_last()
    return [first, CustomRecord.id.desc() if desc else CustomRecord.id.asc()]


async def list_records(
    db: AsyncSession,
    actor: Actor,
    key: str,
    *,
    q: str | None,
    given: dict[str, str],
    sort: str,
    desc: bool,
    page: int,
    size: int,
) -> RecordPage:
    obj = await get_object(db, actor, key)
    where = _filters(obj, q, given)
    total = int(await db.scalar(select(func.count()).select_from(CustomRecord).where(*where)) or 0)
    rows = (
        await db.scalars(
            select(CustomRecord)
            .where(*where)
            .order_by(*_order(obj, sort, desc))
            .offset((page - 1) * size)
            .limit(size)
        )
    ).all()
    return RecordPage(
        items=await _outputs(db, actor, obj, list(rows)), total=total, page=page, size=size
    )


async def all_records(
    db: AsyncSession,
    actor: Actor,
    key: str,
    *,
    q: str | None,
    given: dict[str, str],
    sort: str,
    desc: bool,
    limit: int,
) -> tuple[CustomObject, list[RecordOut]]:
    obj = await get_object(db, actor, key)
    rows = (
        await db.scalars(
            select(CustomRecord)
            .where(*_filters(obj, q, given))
            .order_by(*_order(obj, sort, desc))
            .limit(limit)
        )
    ).all()
    return obj, await _outputs(db, actor, obj, list(rows))


async def _record(db: AsyncSession, obj: CustomObject, record_id: int) -> CustomRecord:
    rec = await db.scalar(
        select(CustomRecord).where(
            CustomRecord.tenant_id == obj.tenant_id,
            CustomRecord.object_id == obj.id,
            CustomRecord.id == record_id,
        )
    )
    if rec is None:
        raise ApiError("not_found", f"That {obj.name.lower()} was not found.", 404)
    return rec


async def get_record(db: AsyncSession, actor: Actor, key: str, record_id: int) -> RecordOut:
    obj = await get_object(db, actor, key)
    rec = await _record(db, obj, record_id)
    return (await _outputs(db, actor, obj, [rec]))[0]


def _audit_values(obj: CustomObject, values: dict[str, Any]) -> str:
    return ", ".join(f["label"] for f in obj.fields if f["key"] in values)[:500]


async def create_record(db: AsyncSession, actor: Actor, key: str, data: RecordIn) -> RecordOut:
    obj = await get_object(db, actor, key, "create")
    values = check_values(obj, data.values)
    await _check_links(db, actor, obj, values, {})
    rec = CustomRecord(
        tenant_id=obj.tenant_id,
        object_id=obj.id,
        title=title_of(obj, values),
        values=values,
        created_by=actor.user.id,
        updated_by=actor.user.id,
    )
    db.add(rec)
    await db.flush()
    await _save_links(db, obj, rec)
    await db.flush()
    await db.refresh(rec)
    record(
        db,
        "crm.custom_record.created",
        user_id=actor.user.id,
        tenant_id=obj.tenant_id,
        details={"object": obj.key, "record_id": rec.id, "title": rec.title[:120]},
    )
    return (await _outputs(db, actor, obj, [rec]))[0]


async def update_record(
    db: AsyncSession, actor: Actor, key: str, record_id: int, data: RecordIn
) -> RecordOut:
    """Changes the fields sent; fields not sent keep their values, and so do fields hidden from
    the person (sent empty, as they never saw them) and text sent back as they were shown it
    (`kept_text`: changed text still carrying a hidden marker is refused). A save that changes
    nothing leaves the record as it was."""
    obj = await get_object(db, actor, key, "edit")
    rec = await _record(db, obj, record_id)
    hidden = current().hidden
    hide = unseen(obj)
    for k in hide:
        if data.values.get(k) not in (None, "", [], rec.values.get(k)):
            raise refuse(next(f for f in fields_of(k) if f in hidden))
    labels = {f["key"]: f["label"] for f in obj.fields}
    sent = {
        k: kept_text(k, v, rec.values.get(k), hidden, labels.get(k))
        for k, v in data.values.items()
        if k not in hide
    }
    merged = {**rec.values, **sent}
    # Values of fields the object no longer has are dropped as the record is saved.
    known = {f["key"] for f in obj.fields}
    merged = {k: v for k, v in merged.items() if k in known or k in data.values}
    values = check_values(obj, merged)
    await _check_links(db, actor, obj, values, rec.values)
    changed = sorted(k for k in set(values) | set(rec.values) if values.get(k) != rec.values.get(k))
    if not changed and rec.attention is None:
        return (await _outputs(db, actor, obj, [rec]))[0]
    rec.values = values
    rec.title = title_of(obj, values)
    rec.attention = None  # saved with every required field filled, so nothing is waiting
    rec.updated_by = actor.user.id
    rec.updated_at = now()
    await db.flush()
    await _save_links(db, obj, rec)
    await db.flush()
    await db.refresh(rec)
    record(
        db,
        "crm.custom_record.updated",
        user_id=actor.user.id,
        tenant_id=obj.tenant_id,
        details={
            "object": obj.key,
            "record_id": rec.id,
            "title": rec.title[:120],
            "changed": _audit_values(obj, {k: 1 for k in changed}),
        },
    )
    return (await _outputs(db, actor, obj, [rec]))[0]


async def delete_record(db: AsyncSession, actor: Actor, key: str, record_id: int) -> None:
    obj = await get_object(db, actor, key, "delete")
    rec = await _record(db, obj, record_id)
    linked = int(
        await db.scalar(
            select(func.count()).where(
                CustomRecordLink.tenant_id == obj.tenant_id,
                CustomRecordLink.target_type == "record",
                CustomRecordLink.target_id == rec.id,
            )
        )
        or 0
    )
    if linked:
        raise ApiError(
            "record_linked",
            f"{linked} other record{'s link' if linked > 1 else ' links'} to this one. "
            "Remove those links first.",
            409,
        )
    title = rec.title
    await db.delete(rec)
    await db.flush()
    record(
        db,
        "crm.custom_record.deleted",
        user_id=actor.user.id,
        tenant_id=obj.tenant_id,
        details={"object": obj.key, "record_id": record_id, "title": title[:120]},
    )


async def related(db: AsyncSession, actor: Actor, kind: str, target_id: int) -> list[RelatedGroup]:
    """Custom records that link to one lead, deal, customer or custom record, by object and field,
    only for objects this person may see. The caller has checked the record itself is visible."""
    tenant_id = actor.session.tenant_id
    objects = {
        o.id: o
        for o in (
            await db.scalars(
                select(CustomObject).where(
                    CustomObject.tenant_id == tenant_id, CustomObject.active.is_(True)
                )
            )
        ).all()
        if "view" in access_of(o, actor)
    }
    groups: list[RelatedGroup] = []
    for obj in sorted(objects.values(), key=lambda o: o.name):
        for field in obj.fields:
            if field["type"] != "lookup" or target_of(field).type != kind:
                continue
            where = and_(
                CustomRecord.tenant_id == tenant_id,
                CustomRecord.object_id == obj.id,
                CustomRecordLink.tenant_id == tenant_id,
                CustomRecordLink.record_id == CustomRecord.id,
                CustomRecordLink.field_key == field["key"],
                CustomRecordLink.target_type == kind,
                CustomRecordLink.target_id == target_id,
            )
            total = int(
                await db.scalar(
                    select(func.count())
                    .select_from(CustomRecord)
                    .join(CustomRecordLink, CustomRecordLink.record_id == CustomRecord.id)
                    .where(where)
                )
                or 0
            )
            rows = (
                await db.execute(
                    select(CustomRecord.id, CustomRecord.title, CustomRecord.updated_at)
                    .join(CustomRecordLink, CustomRecordLink.record_id == CustomRecord.id)
                    .where(where)
                    .order_by(CustomRecord.updated_at.desc())
                    .limit(20)
                )
            ).all()
            groups.append(
                RelatedGroup(
                    objectKey=obj.key,
                    objectName=obj.name,
                    objectPlural=obj.plural,
                    icon=obj.icon,
                    fieldKey=field["key"],
                    fieldLabel=field["label"],
                    total=total,
                    records=[
                        {"id": str(i), "title": shown_title(obj, i, t), "updatedAt": u.isoformat()}
                        for i, t, u in rows
                    ],
                    canCreate="create" in access_of(obj, actor),
                )
            )
    return groups


async def visible_record(db: AsyncSession, actor: Actor, record_id: int) -> None:
    """Not found unless the custom record exists here and this person may see its object."""
    found = await _labels(db, actor, Target("record"), {record_id})
    if record_id not in found:
        raise ApiError("not_found", "Record not found.", 404)


async def search_targets(
    db: AsyncSession, actor: Actor, target: str, object_key: str | None, q: str
) -> list[dict[str, str]]:
    """Records a lookup may point at, for the picker: what this person may see, best match first."""
    from janus_api.crm import crm_access, deals
    from janus_api.crm.service import contact_seen

    tenant_id = actor.session.tenant_id
    like = f"%{q.strip()}%"
    # A phone hidden from the asker is neither matched nor shown.
    by_phone = searchable("phone")

    def person(
        i: int, name: str | None, phone: str | None, company: str | None, noun: str
    ) -> dict[str, str]:
        shown = phone if by_phone else None
        return {
            "id": str(i),
            "label": contact_label(name, phone, None, f"{noun} #{i}"),
            "detail": " · ".join(x for x in (shown, company) if x),
        }

    if target == "lead":
        scope = await crm_access.crm_scope(db, tenant_id, actor.user.id, actor.permissions)
        rows = await db.execute(
            select(Lead.id, Contact.name, Contact.phone_e164, Contact.company)
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(
                *scope.leads(),
                or_(
                    text_like(Contact.name, like),
                    Contact.phone_e164.ilike(phone_like(q)) if by_phone else false(),
                    text_like(Contact.company, like),
                ),
            )
            .order_by(Lead.id.desc())
            .limit(10)
        )
        return [person(i, n, p, c, "Lead") for i, n, p, c in rows]
    if target == "deal":
        query = (await deals.query_for(db, actor)).where(
            or_(text_like(Deal.name, like), text_like(Contact.name, like))
        )
        found = (await db.execute(query.order_by(Deal.id.desc()).limit(10))).all()
        return [
            {"id": str(d.id), "label": d.name, "detail": c.name or ""} for d, _lead, c, _u in found
        ]
    if target in ("customer", "contact"):
        seen = await contact_seen(db, tenant_id, actor.user.id, actor.permissions)
        rows = await db.execute(
            select(Contact.id, Contact.name, Contact.phone_e164, Contact.company)
            .where(
                Contact.tenant_id == tenant_id,
                Contact.archived_at.is_(None),
                seen,
                or_(
                    text_like(Contact.name, like),
                    Contact.phone_e164.ilike(phone_like(q)) if by_phone else false(),
                    text_like(Contact.company, like),
                ),
            )
            .order_by(Contact.id.desc())
            .limit(10)
        )
        return [person(i, n, p, c, "Customer") for i, n, p, c in rows]
    if target == "object" and object_key:
        obj = await get_object(db, actor, object_key)
        rows = await db.execute(
            select(CustomRecord.id, CustomRecord.title)
            .where(*_filters(obj, q or None, {}))
            .order_by(CustomRecord.updated_at.desc())
            .limit(10)
        )
        return [{"id": str(i), "label": shown_title(obj, i, t), "detail": ""} for i, t in rows]
    raise ApiError("invalid_target", "Pick what to search.", 422)


# ---------------------------------------------------------------------------
# Keeping links whole when what they point at goes away
# ---------------------------------------------------------------------------

# A link's target kinds, as other parts of the CRM name what they delete.
LinkKind = Literal["lead", "deal", "customer", "record"]


async def unlink_targets(db: AsyncSession, tenant_id: int, kind: LinkKind, ids: list[int]) -> int:
    """Lookups that point at leads, deals, customers or custom records being deleted or erased
    are cleared. A record whose cleared lookup was required is not refused or left pointing at
    nothing: it is marked as needing attention, and its next save asks for a new link.
    Returns how many links were removed."""
    if not ids:
        return 0
    links = (
        await db.scalars(
            select(CustomRecordLink).where(
                CustomRecordLink.tenant_id == tenant_id,
                CustomRecordLink.target_type == kind,
                CustomRecordLink.target_id.in_(ids),
            )
        )
    ).all()
    if not links:
        return 0
    by_record: dict[int, list[str]] = {}
    for link in links:
        by_record.setdefault(link.record_id, []).append(link.field_key)
    rows = (
        await db.execute(
            select(CustomRecord, CustomObject)
            .join(
                CustomObject,
                (CustomObject.id == CustomRecord.object_id)
                & (CustomObject.tenant_id == CustomRecord.tenant_id),
            )
            .where(CustomRecord.tenant_id == tenant_id, CustomRecord.id.in_(list(by_record)))
        )
    ).all()
    for rec, obj in rows:
        fields = {f["key"]: f for f in obj.fields}
        keys = by_record[rec.id]
        rec.values = {k: v for k, v in rec.values.items() if k not in keys}
        required = [fields[k]["label"] for k in keys if (fields.get(k) or {}).get("required")]
        if required:
            rec.attention = (
                f"The {kind} linked in {', '.join(required)} was deleted. Pick another one."
            )[:300]
    await db.execute(
        delete(CustomRecordLink).where(
            CustomRecordLink.tenant_id == tenant_id,
            CustomRecordLink.id.in_([link.id for link in links]),
        )
    )
    await db.flush()
    return len(links)


async def repoint_targets(
    db: AsyncSession, tenant_id: int, kind: LinkKind, old_ids: list[int], new_id: int
) -> int:
    """Lookups that point at merged-away records point at the record they were merged into.
    Returns how many links moved."""
    old = [i for i in old_ids if i != new_id]
    if not old:
        return 0
    links = (
        await db.scalars(
            select(CustomRecordLink).where(
                CustomRecordLink.tenant_id == tenant_id,
                CustomRecordLink.target_type == kind,
                CustomRecordLink.target_id.in_(old),
            )
        )
    ).all()
    if not links:
        return 0
    by_record: dict[int, list[str]] = {}
    for link in links:
        link.target_id = new_id
        by_record.setdefault(link.record_id, []).append(link.field_key)
    recs = (
        await db.scalars(
            select(CustomRecord).where(
                CustomRecord.tenant_id == tenant_id, CustomRecord.id.in_(list(by_record))
            )
        )
    ).all()
    for rec in recs:
        rec.values = {**rec.values, **{k: str(new_id) for k in by_record[rec.id]}}
    await db.flush()
    return len(links)
