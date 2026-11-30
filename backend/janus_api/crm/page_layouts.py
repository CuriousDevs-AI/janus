"""Page layouts: how fields are arranged on a record's page and form.

Per record type (lead, deal, customer, and each custom object as "object-<key>") an admin groups
fields into named sections and orders them. For leads, deals and customers the arranged fields are
the custom fields set up in CRM Management → Custom Fields ("cf:<id>") and Janus's own built-in
fields ("bi:<key>", such as phone, GSTIN or expected close); for a custom object they are its own
fields (their keys). No saved layout means the default, which is today's page: one "More details"
section with the custom fields in their order (or "Details" for an object), and every built-in
field in its usual place.

A built-in field the admin has not placed stays in its usual place on the page (it is listed under
`standard`). One placed in a section moves there; one in `hidden` is left off the page and its
edit form (its value is kept). Required built-in fields (a record's name and stage) can be moved
but never hidden.

A custom field added after a layout was saved is never lost: it shows at the end of the last
section until the admin places it.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import BigInteger, DateTime, ForeignKey, String, delete, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.db import Base
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm import custom_objects
from janus_api.crm.models import CustomFieldDef

CORE = {"lead": "lead", "deal": "deal", "customer": "contact"}  # layout type → custom field entity
MAX_SECTIONS = 20

# Janus's own fields on each core record, in the order they appear today:
# (key, label, type, required). Required ones can be moved but never hidden.
BUILTINS: dict[str, list[tuple[str, str, str, bool]]] = {
    "lead": [
        ("name", "Name", "text", True),
        ("stage", "Stage", "select", True),
        ("phone", "Phone", "phone", False),
        ("email", "Email", "email", False),
        ("company", "Company", "text", False),
        ("source", "Source", "select", False),
        ("owner", "Owner", "select", False),
        ("next_follow_up", "Next follow-up", "date", False),
        ("campaign", "Campaign", "text", False),
        ("requirement", "Requirement", "longtext", False),
    ],
    "deal": [
        ("name", "Deal name", "text", True),
        ("stage", "Stage", "select", True),
        ("amount", "Value (₹)", "currency", False),
        ("expected_close", "Expected close", "date", False),
        ("next_step", "Next step", "text", False),
        ("deal_type", "Type", "select", False),
        ("forecast", "Forecast", "select", False),
        ("owner", "Owner", "select", False),
        ("requirement", "Requirement", "longtext", False),
    ],
    "customer": [
        ("name", "Name", "text", True),
        ("company", "Company", "text", False),
        ("phone", "Phone", "phone", False),
        ("email", "Email", "email", False),
        ("gstin", "GSTIN", "text", False),
        ("place_of_supply", "Place of supply", "select", False),
        ("payment_terms", "Payment terms", "text", False),
        ("credit_limit", "Credit limit", "currency", False),
    ],
}


class PageLayout(Base):
    __tablename__ = "crm_page_layouts"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    record_type: Mapped[str] = mapped_column(String(60))
    sections: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    hidden: Mapped[list[str]] = mapped_column(JSONB, default=list)
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=60)
    fields: list[str] = Field(default_factory=list, max_length=200)


class LayoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sections: list[SectionIn] = Field(min_length=1, max_length=MAX_SECTIONS)
    # Built-in fields ("bi:<key>") taken off the page and its edit form.
    hidden: list[str] = Field(default_factory=list, max_length=50)


class LayoutField(BaseModel):
    ref: str
    label: str
    type: str
    required: bool
    builtin: bool = False


class LayoutSection(BaseModel):
    title: str
    fields: list[LayoutField]


class LayoutOut(BaseModel):
    recordType: str
    isDefault: bool
    sections: list[LayoutSection]
    # Built-in fields in their usual place on the page (not placed in a section, not hidden).
    standard: list[LayoutField] = Field(default_factory=list)
    # Built-in fields left off the page and its edit form.
    hidden: list[LayoutField] = Field(default_factory=list)
    updatedAt: datetime | None = None


def builtins(record_type: str) -> list[LayoutField]:
    """Janus's own fields on a lead, deal or customer (none for a custom object)."""
    return [
        LayoutField(ref=f"bi:{key}", label=label, type=kind, required=required, builtin=True)
        for key, label, kind, required in BUILTINS.get(record_type, [])
    ]


async def _catalogue(
    db: AsyncSession, actor: Actor, record_type: str
) -> tuple[list[LayoutField], str]:
    """The fields a layout arranges, in their own order, and the default section's title."""
    if record_type in CORE:
        if "leads:read_own" not in actor.permissions:
            raise ApiError("forbidden", "You do not have permission for this action.", 403)
        rows = await db.scalars(
            select(CustomFieldDef)
            .where(
                CustomFieldDef.tenant_id == actor.session.tenant_id,
                CustomFieldDef.entity_type == CORE[record_type],
                CustomFieldDef.active.is_(True),
            )
            .order_by(CustomFieldDef.sort_order, CustomFieldDef.id)
        )
        fields = [
            LayoutField(
                ref=f"cf:{d.id}", label=d.field_name, type=d.field_type, required=d.required
            )
            for d in rows.all()
        ]
        return fields, "More details"
    if record_type.startswith("object-"):
        obj = await custom_objects.get_object(db, actor, record_type.removeprefix("object-"))
        return [
            LayoutField(ref=f["key"], label=f["label"], type=f["type"], required=f["required"])
            for f in obj.fields
        ], "Details"
    raise ApiError("not_found", "That record type does not exist.", 404)


def _arranged(
    catalogue: list[LayoutField], built_in: list[LayoutField], saved: PageLayout
) -> tuple[list[LayoutSection], list[LayoutField], list[LayoutField]]:
    """A saved layout over today's fields: (sections, built-ins in their usual place, hidden)."""
    by_ref = {f.ref: f for f in [*catalogue, *built_in]}
    hidden_refs = {ref for ref in (saved.hidden or []) if ref in by_ref}
    placed: set[str] = set()
    out: list[LayoutSection] = []
    for section in saved.sections:
        fields = []
        for ref in section.get("fields", []):
            if ref in by_ref and ref not in placed and ref not in hidden_refs:
                placed.add(ref)
                fields.append(by_ref[ref])
        out.append(LayoutSection(title=section.get("title", "Details"), fields=fields))
    rest = [f for f in catalogue if f.ref not in placed]
    if rest:
        out[-1].fields.extend(rest)
    standard = [f for f in built_in if f.ref not in placed and f.ref not in hidden_refs]
    hidden = [f for f in built_in if f.ref in hidden_refs]
    return out, standard, hidden


async def get_layout(db: AsyncSession, actor: Actor, record_type: str) -> LayoutOut:
    catalogue, default_title = await _catalogue(db, actor, record_type)
    saved = await db.scalar(
        select(PageLayout).where(
            PageLayout.tenant_id == actor.session.tenant_id,
            PageLayout.record_type == record_type,
        )
    )
    built_in = builtins(record_type)
    if saved is None or not saved.sections:
        return LayoutOut(
            recordType=record_type,
            isDefault=True,
            sections=[LayoutSection(title=default_title, fields=catalogue)],
            standard=built_in,
        )
    sections, standard, hidden = _arranged(catalogue, built_in, saved)
    return LayoutOut(
        recordType=record_type,
        isDefault=False,
        sections=sections,
        standard=standard,
        hidden=hidden,
        updatedAt=saved.updated_at,
    )


async def save_layout(
    db: AsyncSession, actor: Actor, record_type: str, data: LayoutIn
) -> LayoutOut:
    catalogue, _ = await _catalogue(db, actor, record_type)
    built_in = {f.ref: f for f in builtins(record_type)}
    known = {f.ref for f in catalogue} | set(built_in)
    seen: set[str] = set()
    sections: list[dict[str, Any]] = []
    for section in data.sections:
        title = " ".join(section.title.split())
        if not title:
            raise ApiError("invalid_section", "Every section needs a name.", 422)
        for ref in section.fields:
            if ref not in known:
                raise ApiError("unknown_field", "A field in this layout no longer exists.", 422)
            if ref in seen:
                raise ApiError("duplicate_field", "A field can sit in one section only.", 422)
            seen.add(ref)
        sections.append({"title": title, "fields": list(section.fields)})
    hidden: list[str] = []
    for ref in data.hidden:
        field = built_in.get(ref)
        if field is None:
            raise ApiError(
                "unknown_field", "Only Janus's own fields can be hidden from a page.", 422
            )
        if field.required:
            raise ApiError(
                "required_field",
                f"{field.label} is needed on every record, so it cannot be hidden.",
                422,
            )
        if ref in seen or ref in hidden:
            raise ApiError(
                "duplicate_field",
                f"{field.label} is hidden, so it cannot also sit in a section.",
                422,
            )
        hidden.append(ref)
    tenant_id = actor.session.tenant_id
    saved = await db.scalar(
        select(PageLayout).where(
            PageLayout.tenant_id == tenant_id, PageLayout.record_type == record_type
        )
    )
    if saved is None:
        saved = PageLayout(tenant_id=tenant_id, record_type=record_type)
        db.add(saved)
    saved.sections = sections
    saved.hidden = hidden
    saved.updated_by = actor.user.id
    saved.updated_at = now()
    await db.flush()
    record(
        db,
        "crm.page_layout.updated",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "record_type": record_type,
            "sections": " | ".join(s["title"] for s in sections)[:300],
            "hidden": ", ".join(built_in[ref].label for ref in hidden)[:300],
        },
    )
    return await get_layout(db, actor, record_type)


async def reset_layout(db: AsyncSession, actor: Actor, record_type: str) -> LayoutOut:
    await _catalogue(db, actor, record_type)
    tenant_id = actor.session.tenant_id
    await db.execute(
        delete(PageLayout).where(
            PageLayout.tenant_id == tenant_id, PageLayout.record_type == record_type
        )
    )
    record(
        db,
        "crm.page_layout.reset",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"record_type": record_type},
    )
    return await get_layout(db, actor, record_type)
