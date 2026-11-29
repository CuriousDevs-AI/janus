"""Suppression list and the email unsubscribe parts.

Messages are sent through one queue: rows in whatsapp_messages (chats, workflows, sequences),
delivered by whatsapp/worker.py. This module keeps who must not be contacted (unsubscribed,
bounced, complained) and builds the RFC 8058 List-Unsubscribe headers and footer for email.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.channels.models import SuppressionEntry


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
