"""Outbound message worker — claims queued messages and dispatches through providers."""

from __future__ import annotations

import logging

from sqlalchemy import text, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

from janus_api.channels.models import ChannelConnection, OutboundMessage
from janus_api.channels.registry import get_provider
from janus_api.core.security import now
from janus_api.core.tenancy import set_context

log = logging.getLogger("janus")


async def run_once(factory: sessionmaker) -> bool:
    async with factory() as db:
        row = await db.scalar(text("SELECT public.claim_outbound_message()"))
        if not row:
            return False
        msg = await db.get(OutboundMessage, row)
        if not msg:
            return False
        await set_context(db, tenant_id=msg.tenant_id)
        try:
            conn = await db.get(ChannelConnection, msg.connection_id)
            if not conn or conn.status != "active":
                msg.status = "failed"
                msg.error_code = "channel_disconnected"
                msg.status_at = now()
                await db.commit()
                return True

            provider = get_provider(conn.provider)
            result = await provider.send(
                connection_token=conn.business_token_encrypted or conn.smtp_config_encrypted or "",
                recipient=msg.recipient,
                template_name=None,
                template_language=None,
                parameters=msg.rendered_params or {},
                payload=msg.payload or {},
            )
            msg.provider_message_id = result.provider_message_id
            msg.status = "sent"
            msg.sent_at = now()
            msg.status_at = now()
            await db.commit()
        except Exception as exc:
            msg.status = "failed"
            msg.error_code = str(exc)[:80]
            msg.status_at = now()
            await db.commit()
            log.error("outbound send failed: %s", exc)
        return True
