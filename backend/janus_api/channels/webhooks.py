"""Webhook processors for template and account status updates from Meta.

Handles: message_template_status_update, message_template_quality_update,
template_category_update, phone number quality, messaging limit, account updates.
All are idempotent — safe to replay.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.channels.models import ChannelConnection
from janus_api.channels.template_ops import apply_webhook_status


async def process_template_status_update(
    db: AsyncSession,
    tenant_id: int,
    value: dict,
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
        await apply_webhook_status(
            db, tenant_id, name, language, new_status, reason=reason
        )


async def process_template_quality_update(
    db: AsyncSession,
    tenant_id: int,
    value: dict,
) -> None:
    name = value.get("message_template_name", "")
    language = value.get("message_template_language", "")
    quality = value.get("new_quality_score", "")
    if name and language:
        await apply_webhook_status(
            db, tenant_id, name, language, "", quality_score=quality
        )


async def process_category_update(
    db: AsyncSession,
    tenant_id: int,
    value: dict,
) -> None:
    name = value.get("message_template_name", "")
    language = value.get("message_template_language", "")
    new_category = value.get("new_category", "")
    if name and language and new_category:
        await apply_webhook_status(
            db, tenant_id, name, language, "", new_category=new_category
        )


async def process_phone_quality(
    db: AsyncSession,
    tenant_id: int,
    value: dict,
) -> None:
    phone_id = value.get("display_phone_number", "")
    quality = value.get("current_limit", "")
    conn = await db.scalar(
        select(ChannelConnection).where(
            ChannelConnection.tenant_id == tenant_id,
            ChannelConnection.channel == "whatsapp",
        )
    )
    if conn and quality:
        conn.phone_quality = str(quality)[:20]


async def process_messaging_limit(
    db: AsyncSession,
    tenant_id: int,
    value: dict,
) -> None:
    limit_val = value.get("max_daily_conversation_per_phone", "")
    conn = await db.scalar(
        select(ChannelConnection).where(
            ChannelConnection.tenant_id == tenant_id,
            ChannelConnection.channel == "whatsapp",
        )
    )
    if conn and limit_val:
        conn.messaging_limit = str(limit_val)[:20]


async def route_webhook_change(
    db: AsyncSession,
    tenant_id: int,
    field: str,
    value: dict,
) -> None:
    handlers = {
        "message_template_status_update": process_template_status_update,
        "message_template_quality_update": process_template_quality_update,
        "template_category_update": process_category_update,
    }
    handler = handlers.get(field)
    if handler:
        await handler(db, tenant_id, value)
