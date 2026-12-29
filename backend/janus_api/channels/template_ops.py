"""Template lifecycle operations — submit, edit, delete, sync with providers.

Meta is the source of truth for WhatsApp status (C5). Users cannot set
approved/active/paused. Status, rejection reason, quality and category change
only from Meta responses and webhooks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.channels.models import (
    TemplateParameter,
    TemplateStatusHistory,
)
from janus_api.channels.registry import get_provider
from janus_api.channels.validators import validate_whatsapp
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm.template_models import MessageTemplate


async def submit_to_provider(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    template_id: int,
) -> MessageTemplate:
    t = await _load_template(db, tenant_id, template_id)
    if t.channel != "whatsapp":
        raise ApiError("not_whatsapp", "Only WhatsApp templates are submitted to Meta.", 422)

    if t.status not in ("draft", "rejected"):
        raise ApiError(
            "invalid_status",
            f"Cannot submit a template with status '{t.status}'. "
            "Only draft or rejected templates can be submitted.",
            422,
        )

    conn = await _wa_connection(db, tenant_id)
    provider = get_provider(conn.provider)

    vr = validate_whatsapp(_template_data(t))
    if not vr.valid:
        raise ApiError("validation_failed", "; ".join(vr.errors), 422)

    params = await _load_params(db, template_id)
    meta_components = _build_meta_components(t, params)

    result = await provider.submit_template(
        connection_token=_decrypt_token(conn),
        waba_id=conn.waba_id or "",
        name=t.name,
        language=t.language,
        category=t.category or "utility",
        components=meta_components,
        parameter_format=t.components.get("parameter_format", "positional")
        if t.components
        else "positional",
    )

    old_status = t.status
    t.provider_template_id = result.provider_template_id
    t.provider_status = result.status
    t.status = "submitted" if result.status == "PENDING" else result.status.lower()
    t.submitted_at = now()
    t.updated_by = user_id
    t.updated_at = now()

    _record_status_change(db, tenant_id, t.id, old_status, t.status, "api")
    record(
        db,
        "channel.template.submitted",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"template": t.name, "provider_id": result.provider_template_id},
    )
    await db.flush()
    return t


async def edit_on_provider(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    template_id: int,
) -> MessageTemplate:
    t = await _load_template(db, tenant_id, template_id)
    if t.channel != "whatsapp":
        raise ApiError("not_whatsapp", "Only WhatsApp templates are edited on Meta.", 422)

    if t.status not in ("approved", "rejected", "paused"):
        raise ApiError(
            "invalid_status",
            "Only approved, rejected or paused templates can be edited on Meta.",
            422,
        )

    if not t.provider_template_id:
        raise ApiError("not_submitted", "This template has not been submitted to Meta yet.", 422)

    _check_edit_limits(t)

    conn = await _wa_connection(db, tenant_id)
    provider = get_provider(conn.provider)
    params = await _load_params(db, template_id)
    meta_components = _build_meta_components(t, params)

    result = await provider.edit_template(
        connection_token=_decrypt_token(conn),
        provider_template_id=t.provider_template_id,
        components=meta_components,
        parameter_format=t.components.get("parameter_format", "positional")
        if t.components
        else "positional",
    )

    old_status = t.status
    t.provider_status = result.status
    t.status = "submitted" if result.status == "PENDING" else result.status.lower()
    t.updated_by = user_id
    t.updated_at = now()

    edited = now()
    parts = {k: v for k, v in (t.components or {}).items() if k not in _OLD_EDIT_COUNTS}
    times = [*_recent_edits(t, edited), edited]
    t.components = {**parts, "_edit_times": [at.isoformat() for at in times]}

    _record_status_change(db, tenant_id, t.id, old_status, t.status, "api")
    record(
        db,
        "channel.template.edited_on_provider",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"template": t.name},
    )
    await db.flush()
    return t


async def delete_on_provider(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
    template_id: int,
) -> None:
    t = await _load_template(db, tenant_id, template_id)
    if t.channel != "whatsapp" or not t.provider_template_id:
        raise ApiError("not_submitted", "This template has not been submitted to Meta.", 422)

    conn = await _wa_connection(db, tenant_id)
    provider = get_provider(conn.provider)

    await provider.delete_template(
        connection_token=_decrypt_token(conn),
        provider_template_id=t.provider_template_id,
        waba_id=conn.waba_id or "",
        name=t.name,
    )

    old_status = t.status
    t.provider_template_id = None
    t.provider_status = None
    t.status = "draft"
    t.updated_by = user_id
    t.updated_at = now()

    _record_status_change(db, tenant_id, t.id, old_status, "draft", "api")
    record(
        db,
        "channel.template.deleted_on_provider",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"template": t.name},
    )
    await db.flush()


async def sync_from_provider(
    db: AsyncSession,
    tenant_id: int,
    user_id: int,
) -> int:
    conn = await _wa_connection(db, tenant_id)
    provider = get_provider(conn.provider)

    remote = await provider.sync_templates(
        connection_token=_decrypt_token(conn),
        waba_id=conn.waba_id or "",
    )

    updated = 0
    for item in remote:
        t = await db.scalar(
            select(MessageTemplate).where(
                MessageTemplate.tenant_id == tenant_id,
                MessageTemplate.name == item.name,
                MessageTemplate.language == item.language,
                MessageTemplate.channel == "whatsapp",
                MessageTemplate.active.is_(True),
            )
        )
        if not t:
            continue

        changed = False
        if t.provider_template_id != item.provider_template_id:
            t.provider_template_id = item.provider_template_id
            changed = True

        new_status = item.status.lower()
        if new_status in ("approved", "rejected", "paused", "disabled", "pending"):
            if t.status != new_status:
                old_status = t.status
                t.status = new_status
                t.provider_status = item.status
                _record_status_change(db, tenant_id, t.id, old_status, new_status, "sync")
                changed = True

        if item.rejection_reason and t.rejection_reason != item.rejection_reason:
            t.rejection_reason = item.rejection_reason
            changed = True
        if item.quality_score and t.quality_rating != item.quality_score:
            t.quality_rating = item.quality_score
            changed = True
        if item.category and t.category != item.category.lower():
            t.category = item.category.lower()
            changed = True

        if new_status == "approved" and not t.approved_at:
            t.approved_at = now()

        if changed:
            t.updated_at = now()
            updated += 1

    record(
        db,
        "channel.templates.synced",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"count": updated, "total_remote": len(remote)},
    )
    await db.flush()
    return updated


async def apply_webhook_status(
    db: AsyncSession,
    tenant_id: int,
    template_name: str,
    language: str,
    new_status: str,
    reason: str | None = None,
    quality_score: str | None = None,
    new_category: str | None = None,
) -> None:
    t = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.name == template_name,
            MessageTemplate.language == language,
            MessageTemplate.channel == "whatsapp",
            MessageTemplate.active.is_(True),
        )
    )
    if not t:
        return

    old_status = t.status
    mapped_status = new_status.lower()
    if mapped_status == "pending":
        mapped_status = "pending_review"  # Janus's own word for Meta still looking at it.
    if mapped_status in ("approved", "rejected", "paused", "disabled", "pending_review"):
        t.status = mapped_status
        t.provider_status = new_status

    if reason and reason != "NONE":  # Meta sends "NONE" with an approval.
        t.rejection_reason = reason
    if quality_score:
        t.quality_rating = quality_score
    if new_category:
        t.category = new_category.lower()

    if mapped_status == "approved" and not t.approved_at:
        t.approved_at = now()

    t.updated_at = now()
    _record_status_change(db, tenant_id, t.id, old_status, mapped_status, "webhook")
    await db.flush()


# Meta's rule for an approved template: one edit in any 24 hours, ten in any 30 days (rolling).
# The times of its edits on Meta in the last 30 days are kept with its parts (`_edit_times`,
# server-owned: never on the editor's form, kept by a save of it in crm/template_service).
_EDIT_DAY = timedelta(hours=24)
_EDIT_MONTH = timedelta(days=30)
_EDITS_PER_MONTH = 10
# Kept before `_edit_times`: counts that never aged, and the last edit's time.
_OLD_EDIT_COUNTS = ("_edits_today", "_edits_month", "_last_edit_at")


def _recent_edits(t: MessageTemplate, at: datetime) -> list[datetime]:
    """When the template was edited on Meta in the 30 days before `at`, oldest first."""
    comp = t.components or {}
    last = comp.get("_last_edit_at")
    kept = comp.get("_edit_times") or ([last] if last else [])
    times = sorted(datetime.fromisoformat(str(x)) for x in cast(list[object], kept))
    return [x for x in times if at - x < _EDIT_MONTH]


def _check_edit_limits(t: MessageTemplate) -> None:
    if t.status in ("rejected", "paused"):
        return
    at = now()
    edits = _recent_edits(t, at)
    if edits and at - edits[-1] < _EDIT_DAY:
        raise ApiError(
            "edit_limit_daily",
            "An approved template can be edited once per 24 hours. Try again tomorrow.",
            429,
        )
    if len(edits) >= _EDITS_PER_MONTH:
        raise ApiError(
            "edit_limit_monthly",
            "An approved template can be edited at most 10 times per 30 days.",
            429,
        )


def _record_status_change(
    db: AsyncSession,
    tenant_id: int,
    template_id: int,
    old_status: str | None,
    new_status: str,
    source: str,
) -> None:
    db.add(
        TemplateStatusHistory(
            template_id=template_id,
            tenant_id=tenant_id,
            old_status=old_status,
            new_status=new_status,
            source=source,
        )
    )


async def _load_template(db: AsyncSession, tenant_id: int, template_id: int) -> MessageTemplate:
    t = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.id == template_id,
            MessageTemplate.active.is_(True),
        )
    )
    if not t:
        raise ApiError("template_not_found", "Template not found.", 404)
    return t


async def _load_params(db: AsyncSession, template_id: int) -> list[TemplateParameter]:
    rows = (
        (
            await db.execute(
                select(TemplateParameter)
                .where(TemplateParameter.template_id == template_id)
                .order_by(TemplateParameter.position)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


@dataclass(frozen=True)
class TemplateAccount:
    """The real WhatsApp number templates are managed through: its Business Account and token."""

    provider: str
    waba_id: str | None
    token_encrypted: str


# Templates are submitted to Meta's Graph API with the business's own token: numbers connected
# to Meta directly or through Embedded Signup. A BSP (Gupshup, WATI …) keeps templates in its own
# dashboard.
META_PROVIDERS = ("meta", "meta_es")


async def _wa_connection(db: AsyncSession, tenant_id: int) -> TemplateAccount:
    from janus_api.sources.models import SourceConnection
    from janus_api.whatsapp.models import WhatsAppConnection

    row = await db.scalar(
        select(WhatsAppConnection)
        .join(SourceConnection, SourceConnection.id == WhatsAppConnection.connection_id)
        .where(
            WhatsAppConnection.tenant_id == tenant_id,
            WhatsAppConnection.channel == "whatsapp",
            WhatsAppConnection.provider.in_(META_PROVIDERS),
            SourceConnection.status != "disconnected",
        )
        .order_by(WhatsAppConnection.is_default.desc(), WhatsAppConnection.id)
        .limit(1)
    )
    if row is None:
        raise ApiError(
            "whatsapp_not_connected",
            "Connect a WhatsApp number through Meta in Business Management → Plugins first. "
            "Numbers on a provider such as Gupshup or WATI manage templates in its dashboard.",
            404,
        )
    return TemplateAccount(
        provider="meta_cloud", waba_id=row.waba_id, token_encrypted=row.access_token_encrypted
    )


def _decrypt_token(conn: TemplateAccount) -> str:
    from cryptography.fernet import InvalidToken

    from janus_api.core.security import cipher

    if not conn.token_encrypted:
        raise ApiError("no_token", "WhatsApp access token not found.", 503)
    try:
        return cipher().decrypt(conn.token_encrypted.encode()).decode()
    except InvalidToken as error:
        raise ApiError(
            "encryption_unavailable", "WhatsApp credentials could not be decrypted.", 503
        ) from error


def _template_data(t: MessageTemplate) -> dict[str, Any]:
    return {
        "name": t.name,
        "category": t.category,
        "language": t.language,
        "components": t.components or {},
        "parameter_format": (t.components or {}).get("parameter_format", "positional"),
        "parameters": [],
    }


def _build_meta_components(
    t: MessageTemplate, params: list[TemplateParameter]
) -> list[dict[str, Any]]:
    comp = t.components or {}
    meta: list[dict[str, Any]] = []

    header = comp.get("header", {})
    if isinstance(header, dict) and header.get("type", "none") != "none":
        meta_header: dict[str, Any] = {"type": "HEADER"}
        if header["type"] == "text":
            meta_header["format"] = "TEXT"
            meta_header["text"] = header.get("text", "")
            header_params = [p for p in params if p.param_name.startswith("header_")]
            if header_params:
                meta_header["example"] = {"header_text": [p.sample_value for p in header_params]}
        elif header["type"] in ("image", "video", "document"):
            meta_header["format"] = header["type"].upper()
            if header.get("sample_handle"):
                meta_header["example"] = {"header_handle": [header["sample_handle"]]}
        meta.append(meta_header)

    body_text = comp.get("body", "")
    if body_text:
        meta_body: dict[str, Any] = {"type": "BODY", "text": body_text}
        body_params = [p for p in params if not p.param_name.startswith("header_")]
        if body_params:
            meta_body["example"] = {"body_text": [[p.sample_value for p in body_params]]}
        meta.append(meta_body)

    footer = comp.get("footer", "")
    if footer:
        meta.append({"type": "FOOTER", "text": footer})

    buttons = comp.get("buttons", [])
    if buttons:
        meta_buttons = []
        for b in buttons:
            btn: dict[str, Any] = {"type": b["type"].upper(), "text": b.get("text", "")}
            if b["type"] == "url":
                btn["url"] = b.get("url", "")
            elif b["type"] == "phone_number":
                btn["phone_number"] = b.get("phone_number", "")
            elif b["type"] == "copy_code":
                btn["example"] = b.get("example", "123456")
            meta_buttons.append(btn)
        meta.append({"type": "BUTTONS", "buttons": meta_buttons})

    return meta
