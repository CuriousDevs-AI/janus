"""Webhook processors for template and account status updates from Meta.

Handles: message_template_status_update, message_template_quality_update,
template_category_update, phone number quality, messaging limit, account updates.
All are idempotent — safe to replay.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.channels.template_ops import apply_webhook_status
from janus_api.whatsapp.models import WhatsAppConnection


async def process_template_status_update(
    db: AsyncSession,
    tenant_id: int,
    value: dict[str, Any],
) -> None:
    event = value.get("event", "")
    name = value.get("message_template_name", "")
    language = value.get("message_template_language", "")
    reason = value.get("reason")

    status_map = {
        "APPROVED": "APPROVED",
        "REJECTED": "REJECTED",
        "PENDING_DELETION": "DISABLED",
        "DISABLED": "DISABLED",
        "PAUSED": "PAUSED",
        "IN_APPEAL": "PENDING",
    }
    new_status = status_map.get(event, event)
    if name and language:
        await apply_webhook_status(db, tenant_id, name, language, new_status, reason=reason)


async def process_template_quality_update(
    db: AsyncSession,
    tenant_id: int,
    value: dict[str, Any],
) -> None:
    name = value.get("message_template_name", "")
    language = value.get("message_template_language", "")
    quality = value.get("new_quality_score", "")
    if name and language:
        await apply_webhook_status(db, tenant_id, name, language, "", quality_score=quality)


async def process_category_update(
    db: AsyncSession,
    tenant_id: int,
    value: dict[str, Any],
) -> None:
    name = value.get("message_template_name", "")
    language = value.get("message_template_language", "")
    new_category = value.get("new_category", "")
    if name and language and new_category:
        await apply_webhook_status(db, tenant_id, name, language, "", new_category=new_category)


async def _number(
    db: AsyncSession, tenant_id: int, value: dict[str, Any]
) -> WhatsAppConnection | None:
    """The real number an account update is about (by its display number, else the default)."""
    phone = str(value.get("display_phone_number", "")).lstrip("+")
    rows = (
        await db.scalars(
            select(WhatsAppConnection)
            .where(
                WhatsAppConnection.tenant_id == tenant_id,
                WhatsAppConnection.channel == "whatsapp",
            )
            .order_by(WhatsAppConnection.is_default.desc(), WhatsAppConnection.id)
        )
    ).all()
    digits = "".join(ch for ch in phone if ch.isdigit())
    for row in rows:
        if digits and "".join(ch for ch in row.display_phone if ch.isdigit()) == digits:
            return row
    return rows[0] if rows else None


async def process_phone_quality(
    db: AsyncSession,
    tenant_id: int,
    value: dict[str, Any],
) -> None:
    quality = value.get("current_limit", "")
    conn = await _number(db, tenant_id, value)
    if conn and quality:
        conn.quality_rating = str(quality)[:20]


async def process_messaging_limit(
    db: AsyncSession,
    tenant_id: int,
    value: dict[str, Any],
) -> None:
    limit_val = value.get("max_daily_conversation_per_phone", "")
    conn = await _number(db, tenant_id, value)
    if conn and limit_val:
        conn.messaging_limit = str(limit_val)[:40]


async def route_webhook_change(
    db: AsyncSession,
    tenant_id: int,
    field: str,
    value: dict[str, Any],
) -> None:
    handlers = {
        "message_template_status_update": process_template_status_update,
        "message_template_quality_update": process_template_quality_update,
        "template_category_update": process_category_update,
    }
    handler = handlers.get(field)
    if handler:
        await handler(db, tenant_id, value)
