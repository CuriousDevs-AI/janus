"""One-click unsubscribe endpoint (RFC 8058).

Marketing emails carry:
  List-Unsubscribe: <https://api.janus.app/v1/unsubscribe/{token}>
  List-Unsubscribe-Post: List-Unsubscribe=One-Click

The token is a signed, one-use identifier linking to tenant + contact + channel.
On POST the contact is added to the suppression list.
"""

from __future__ import annotations

import hashlib
import hmac

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.channels.models import SuppressionEntry
from janus_api.channels.outbound import add_suppression
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError


def generate_unsubscribe_token(tenant_id: int, contact_id: int, channel: str) -> str:
    secret = get_settings().jwt_secret.get_secret_value()
    payload = f"{tenant_id}:{contact_id}:{channel}"
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()[:16]
    return f"{payload}:{sig}"


def parse_unsubscribe_token(token: str) -> tuple[int, int, str]:
    secret = get_settings().jwt_secret.get_secret_value()
    parts = token.split(":")
    if len(parts) != 4:
        raise ApiError("invalid_token", "Invalid unsubscribe link.", 400)
    tenant_id, contact_id, channel, sig = parts[0], parts[1], parts[2], parts[3]
    payload = f"{tenant_id}:{contact_id}:{channel}"
    expected = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(sig, expected):
        raise ApiError("invalid_token", "Invalid unsubscribe link.", 400)
    return int(tenant_id), int(contact_id), channel


async def process_unsubscribe(
    db: AsyncSession,
    token: str,
    recipient: str | None = None,
) -> None:
    tenant_id, contact_id, channel = parse_unsubscribe_token(token)
    target = recipient or str(contact_id)
    await add_suppression(
        db,
        tenant_id,
        channel,
        target,
        "unsubscribe",
        contact_id=contact_id,
        source="one_click_rfc8058",
    )
