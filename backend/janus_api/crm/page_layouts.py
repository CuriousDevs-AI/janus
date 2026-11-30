"""Page layouts: how the company's own fields are arranged on a record's page and form.

Per record type (lead, deal, customer, and each custom object as "object-<key>") an admin groups
fields into named sections and orders them. For leads, deals and customers the arranged fields are
the custom fields set up in CRM Management → Custom Fields ("cf:<id>"); for a custom object they
are its own fields (their keys). No saved layout means the default, which is today's page: one
"More details" section with the custom fields in their order (or "Details" for an object).

A field added after a layout was saved is never lost: it shows at the end of the last section
until the admin places it.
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


class PageLayout(Base):
    __tablename__ = "crm_page_layouts"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    record_type: Mapped[str] = mapped_column(String(60))
    sections: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=60)
    fields: list[str] = Field(default_factory=list, max_length=200)


class LayoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sections: list[SectionIn] = Field(min_length=1, max_length=MAX_SECTIONS)


class LayoutField(BaseModel):
    ref: str
    label: str
    type: str
    required: bool


class LayoutSection(BaseModel):
    title: str
    fields: list[LayoutField]


class LayoutOut(BaseModel):
    recordType: str
    isDefault: bool
    sections: list[LayoutSection]
    updatedAt: datetime | None = None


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


def _arranged(catalogue: list[LayoutField], sections: list[dict[str, Any]]) -> list[LayoutSection]:
    by_ref = {f.ref: f for f in catalogue}
    placed: set[str] = set()
    out: list[LayoutSection] = []
    for section in sections:
        fields = []
        for ref in section.get("fields", []):
            if ref in by_ref and ref not in placed:
                placed.add(ref)
                fields.append(by_ref[ref])
        out.append(LayoutSection(title=section.get("title", "Details"), fields=fields))
    rest = [f for f in catalogue if f.ref not in placed]
    if rest:
        out[-1].fields.extend(rest)
    return out


async def get_layout(db: AsyncSession, actor: Actor, record_type: str) -> LayoutOut:
    catalogue, default_title = await _catalogue(db, actor, record_type)
    saved = await db.scalar(
        select(PageLayout).where(
            PageLayout.tenant_id == actor.session.tenant_id,
            PageLayout.record_type == record_type,
        )
    )
    if saved is None or not saved.sections:
        return LayoutOut(
            recordType=record_type,
            isDefault=True,
            sections=[LayoutSection(title=default_title, fields=catalogue)],
        )
    return LayoutOut(
        recordType=record_type,
        isDefault=False,
        sections=_arranged(catalogue, saved.sections),
        updatedAt=saved.updated_at,
    )


async def save_layout(
    db: AsyncSession, actor: Actor, record_type: str, data: LayoutIn
) -> LayoutOut:
    catalogue, _ = await _catalogue(db, actor, record_type)
    known = {f.ref for f in catalogue}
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
