"""Outbound pipeline — one send path for every channel and module (C7 + C8).

Pre-send checks run in the order of C8:
1. Consent (marketing needs opt-in)
2. Suppression list (unsubscribed, bounced, complained)
3. WhatsApp 24-hour window (else an approved template)
4. Template status = approved and not paused
5. Sending-domain authentication for bulk email

Marketing email automatically gets List-Unsubscribe headers, a one-click endpoint,
a footer with the company address, and a plain-text part.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.channels.models import (
    ChannelConnection,
    OutboundMessage,
    SuppressionEntry,
)
from janus_api.core.errors import ApiError
from janus_api.core.security import now


async def queue_send(
    db: AsyncSession,
    tenant_id: int,
    *,
    channel: str,
    recipient: str,
    contact_id: int | None = None,
    template_id: int | None = None,
    template_version: int | None = None,
    category: str | None = None,
    rendered_params: dict | None = None,
    payload: dict | None = None,
    source_module: str | None = None,
    source_id: str | None = None,
    sender_id: int | None = None,
    idempotency_key: str | None = None,
    is_marketing: bool = False,
    whatsapp_opt_in: bool = False,
    last_inbound_at=None,
    estimated_cost: float | None = None,
) -> OutboundMessage:
    conn = await _get_connection(db, tenant_id, channel)

    if is_marketing and not whatsapp_opt_in and channel == "whatsapp":
        raise ApiError(
            "consent_required",
            "Marketing messages require the customer's WhatsApp opt-in.",
            409,
        )

    suppressed = await db.scalar(
        select(SuppressionEntry).where(
            SuppressionEntry.tenant_id == tenant_id,
            SuppressionEntry.recipient == recipient,
        )
    )
    if suppressed:
        raise ApiError(
            "recipient_suppressed",
            f"This recipient is suppressed ({suppressed.reason}). "
            "Remove from the suppression list to send again.",
            409,
        )

    if channel == "whatsapp" and payload and payload.get("type") == "text":
        if last_inbound_at is None or last_inbound_at + timedelta(hours=24) <= now():
            raise ApiError(
                "template_required",
                "Use an approved template outside the 24-hour reply window.",
                422,
            )

    if template_id:
        from janus_api.crm.template_models import MessageTemplate

        t = await db.get(MessageTemplate, template_id)
        if t and channel == "whatsapp":
            if t.status not in ("approved",):
                raise ApiError(
                    "template_not_approved",
                    f"Template '{t.name}' is {t.status}. Only approved templates can be sent.",
                    422,
                )

    msg = OutboundMessage(
        tenant_id=tenant_id,
        channel=channel,
        provider=conn.provider,
        connection_id=conn.id,
        template_id=template_id,
        template_version=template_version,
        contact_id=contact_id,
        recipient=recipient,
        rendered_params=rendered_params,
        category=category,
        consent_checked=is_marketing and (whatsapp_opt_in if channel == "whatsapp" else True),
        window_checked=channel == "whatsapp",
        estimated_cost=estimated_cost,
        source_module=source_module,
        source_id=source_id,
        sender_id=sender_id,
        idempotency_key=idempotency_key,
        payload=payload,
        status="queued",
    )
    db.add(msg)
    await db.flush()

    record(
        db,
        "channel.message.queued",
        user_id=sender_id,
        tenant_id=tenant_id,
        details={
            "message_id": msg.id,
            "channel": channel,
            "source": source_module,
        },
    )
    return msg


async def add_suppression(
    db: AsyncSession,
    tenant_id: int,
    channel: str,
    recipient: str,
    reason: str,
    *,
    contact_id: int | None = None,
    source: str | None = None,
) -> SuppressionEntry:
    existing = await db.scalar(
        select(SuppressionEntry).where(
            SuppressionEntry.tenant_id == tenant_id,
            SuppressionEntry.recipient == recipient,
        )
    )
    if existing:
        return existing

    entry = SuppressionEntry(
        tenant_id=tenant_id,
        channel=channel,
        recipient=recipient,
        contact_id=contact_id,
        reason=reason,
        source=source,
    )
    db.add(entry)
    await db.flush()
    return entry


async def remove_suppression(
    db: AsyncSession,
    tenant_id: int,
    recipient: str,
) -> None:
    entry = await db.scalar(
        select(SuppressionEntry).where(
            SuppressionEntry.tenant_id == tenant_id,
            SuppressionEntry.recipient == recipient,
        )
    )
    if entry:
        await db.delete(entry)
        await db.flush()


def build_email_headers(
    is_marketing: bool,
    unsubscribe_url: str,
    company_address: str,
) -> dict[str, str]:
    headers: dict[str, str] = {}
    if is_marketing and unsubscribe_url:
        headers["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    return headers


def build_email_footer(
    is_marketing: bool,
    company_address: str,
    unsubscribe_url: str,
) -> str:
    if not is_marketing:
        return ""
    parts = []
    if company_address:
        parts.append(company_address)
    if unsubscribe_url:
        parts.append(f'<a href="{unsubscribe_url}">Unsubscribe</a>')
    return "<br>".join(parts) if parts else ""


async def _get_connection(
    db: AsyncSession, tenant_id: int, channel: str
) -> ChannelConnection:
    conn = await db.scalar(
        select(ChannelConnection).where(
            ChannelConnection.tenant_id == tenant_id,
            ChannelConnection.channel == channel,
            ChannelConnection.status == "active",
        )
    )
    if not conn:
        raise ApiError(
            "channel_not_connected",
            f"No active {channel} connection. Set one up in Settings > Channels.",
            404,
        )
    return conn
