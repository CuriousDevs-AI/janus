"""What Meta requires of an app before it may go live: the Deauthorize and Data Deletion callbacks.

Set in the App Dashboard (Facebook Login for Business → Settings → Deauthorize callback URL, and
App settings → Basic → User data deletion → Data deletion callback URL).

- Both are POSTed as `signed_request`: "<signature>.<payload>", each base64url; the signature is
  HMAC-SHA256 of the encoded payload with the app secret. The payload names the person (user_id,
  the app-scoped id) who removed Janus from their Facebook account or asked for deletion.
  https://developers.facebook.com/docs/development/create-an-app/app-dashboard/data-deletion-callback
- Deauthorize: the tokens that sign-in gave are forgotten and the account asks to be connected
  again. Pages, routes and history stay, so connecting again carries on.
- Data deletion: also the person's Facebook id, their name on the account, and the Pages the
  sign-in reached. The company's own customers, leads and chats are its records, not the
  person's Facebook data, and stay (privacy requests about those go to the company).
- The answer to a deletion must carry a page where the person can check it and a code. The work
  is done before answering, so the code is signed rather than stored: it says when, not who.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.core.tenancy import set_context
from janus_api.plugins.models import MetaPage, PluginConnection
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp.models import WhatsAppConnection

REMOVED = "Janus was removed from the Facebook account that connected this. Connect Meta again."


def _decode(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


def person(body: bytes) -> str:
    """The app-scoped id in a genuine signed_request; refuses anything else."""
    secret = get_settings().meta_secret
    if not secret:
        raise ApiError("meta_not_configured", "Meta is not set up on this server.", 503)
    bad = ApiError("invalid_signature", "Invalid Meta signature.", 401)
    try:
        signature, _, payload = parse_qs(body.decode("ascii"))["signed_request"][0].partition(".")
        given = _decode(signature)
    except (KeyError, ValueError) as error:
        raise bad from error
    expected = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    if not payload or not hmac.compare_digest(given, expected):
        raise bad
    try:
        data = json.loads(_decode(payload))
    except ValueError as error:
        raise bad from error
    user = str(data.get("user_id") or "") if isinstance(data, dict) else ""
    if not user.isascii() or not user.isdigit() or len(user) > 40:
        raise ApiError("invalid_payload", "The request names nobody.", 422)
    return user


async def forget(db: AsyncSession, user: str, *, erase: bool) -> int:
    """Forgets every sign-in this person gave Janus, in every company; how many accounts."""
    rows = (await db.execute(text("SELECT * FROM public.meta_accounts_of(:u)"), {"u": user})).all()
    for row in rows:
        await set_context(db, tenant_id=int(row.tenant_id))
        plugin = await db.get(PluginConnection, int(row.plugin_connection_id))
        if plugin is not None:
            await _forget_one(db, plugin, erase)
            await db.flush()
    return len(rows)


async def _forget_one(db: AsyncSession, plugin: PluginConnection, erase: bool) -> None:
    nothing = cipher().encrypt(b"").decode()  # The columns are required; an empty token is none.
    plugin.credentials_encrypted = None
    plugin.token_expires_at = None
    if plugin.status != "disconnected":
        plugin.status = "disconnected" if erase else "needs_attention"
        plugin.last_error, plugin.last_error_at = REMOVED, now()
    plugin.updated_at = now()
    number = await db.scalar(
        select(WhatsAppConnection).where(
            WhatsAppConnection.tenant_id == plugin.tenant_id,
            WhatsAppConnection.plugin_connection_id == plugin.id,
        )
    )
    if number is not None:
        number.access_token_encrypted = nothing
    if erase:
        config: dict[str, Any] = dict(plugin.config or {})
        for key in ("meta_user_id", "scopes", "token_type"):
            config.pop(key, None)
        plugin.config = config
        await db.execute(delete(MetaPage).where(MetaPage.plugin_connection_id == plugin.id))
        for source in (
            await db.scalars(
                select(SourceConnection).where(SourceConnection.plugin_connection_id == plugin.id)
            )
        ).all():
            source.status = "disconnected"
            if plugin.plugin == "meta_lead_ads":
                source.name = "Meta Lead Ads"
        if plugin.plugin == "meta_lead_ads":
            plugin.label = "Meta Lead Ads"  # It was named after the person who signed in.
    else:
        for page in (
            await db.scalars(select(MetaPage).where(MetaPage.plugin_connection_id == plugin.id))
        ).all():
            page.page_token_encrypted = nothing
            page.status, page.last_error = "needs_attention", REMOVED
    record(
        db,
        "plugin.meta_data_deleted" if erase else "plugin.meta_removed",
        tenant_id=plugin.tenant_id,
        details={"connection_id": plugin.id, "plugin": plugin.plugin},
    )


def _mac(stem: str) -> str:
    key = get_settings().jwt_secret.get_secret_value().encode()
    return hmac.new(key, b"meta-deletion:" + stem.encode(), hashlib.sha256).hexdigest()[:16]


def confirmation() -> str:
    stem = f"{int(time.time()):08x}{secrets.token_hex(4)}"
    return stem + _mac(stem)


def status_url(code: str) -> str:
    return f"{str(get_settings().public_api_url).rstrip('/')}/v1/ingest/meta/data-deletion/{code}"


def confirmed_on(code: str) -> datetime:
    """When the deletion with this code was done; 404 for a code Janus never gave."""
    stem, mac = code[:16], code[16:]
    if len(code) != 32 or not code.isascii() or not hmac.compare_digest(mac, _mac(stem)):
        raise ApiError("not_found", "Janus gave no such confirmation code.", 404)
    return datetime.fromtimestamp(int(stem[:8], 16), UTC)


def page(when: datetime) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex"><title>Facebook data deleted – Janus</title>'
        "<style>body{font:16px/1.6 system-ui,sans-serif;max-width:34rem;margin:15vh auto;"
        "padding:0 1rem;color:#1a1a1a}h1{font-size:1.25rem}</style></head><body>"
        "<h1>Your Facebook data has been deleted from Janus</h1>"
        f"<p>Done on {when:%d %B %Y} at {when:%H:%M} UTC. Janus no longer holds your Facebook "
        "sign-in, your Facebook id or the list of Pages it reached.</p>"
        "<p>A business you wrote to, or whose form you filled in, keeps its own records of that. "
        "To have those deleted, ask that business.</p></body></html>"
    )
