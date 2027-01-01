"""Janus's one Meta app webhook: Pages (leadgen, Messenger), Instagram, WhatsApp.

Set in the App Dashboard → Webhooks for the objects Page, Instagram and WhatsApp Business Account
(the same URL for each): https://<api>/v1/ingest/meta with JANUS_META_WEBHOOK_VERIFY_TOKEN.

- Verification: GET with hub.mode=subscribe, hub.verify_token and hub.challenge; answer the
  challenge when the token matches, 403 otherwise.
- Every POST is signed: X-Hub-Signature-256 = "sha256=" + HMAC-SHA256(app secret, raw body).
  Checked on the raw bytes before anything is parsed, in constant time.
- Meta wants a quick 200 and retries failed deliveries (for up to 36 hours), so each change is
  only kept here (deduplicated on its lead or message id) and processed by the worker.
https://developers.facebook.com/docs/graph-api/webhooks/getting-started
"""

import hashlib
import hmac
import json
from typing import Any

from fastapi import Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.plugins.models import MetaPage, PluginConnection
from janus_api.plugins.providers import meta_chat, meta_leads
from janus_api.plugins.providers.meta_graph import as_dict
from janus_api.sources.ingest import parse_json
from janus_api.sources.models import SourceConnection

# Meta batches up to 1000 changes in one delivery, and WhatsApp's past chats come in big pieces.
MAX_BODY = 4 * 1024 * 1024


def verify(request: Request) -> str:
    expected = get_settings().meta_verify_token
    supplied = request.query_params.get("hub.verify_token", "")
    challenge = request.query_params.get("hub.challenge", "")
    if (
        not expected
        or request.query_params.get("hub.mode") != "subscribe"
        or not challenge
        or len(challenge) > 256
        or not hmac.compare_digest(supplied.encode(), expected.encode())
    ):
        raise ApiError("invalid_verification", "Invalid Meta verification.", 403)
    return challenge


def signed(body: bytes, header: str) -> bool:
    secret = get_settings().meta_secret
    if not secret:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.strip().lower().encode())


async def read(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            raise ApiError("payload_too_large", "Payload too large.", 413)
    return bytes(body)


async def receive(db: AsyncSession, request: Request) -> int:
    """Keeps every change in a signed delivery; returns how many were kept."""
    if not get_settings().meta_secret:
        raise ApiError("meta_not_configured", "Meta is not set up on this server.", 503)
    body = await read(request)
    if not signed(body, request.headers.get("X-Hub-Signature-256", "")):
        raise ApiError("invalid_signature", "Invalid Meta signature.", 401)
    payload = parse_json(body)
    kind = payload.get("object")
    if kind == "whatsapp_business_account":
        from janus_api.whatsapp.ingest import file_app_payload

        await file_app_payload(db, payload)
        return 1
    entries = payload.get("entry")
    if kind not in ("page", "instagram") or not isinstance(entries, list):
        return 0  # Another object (user, permissions…): nothing Janus files.
    kept = 0
    for entry in entries[:1000]:
        if not isinstance(entry, dict):
            continue
        account = str(entry.get("id") or "")
        if kind == "page":
            changes = entry.get("changes")
            for change in changes if isinstance(changes, list) else []:
                if isinstance(change, dict) and change.get("field") == "leadgen":
                    value = change.get("value")
                    if isinstance(value, dict):
                        kept += await file_lead(db, value)
        messages = entry.get("messaging")
        for item in messages if isinstance(messages, list) else []:
            if isinstance(item, dict):
                channel = "messenger" if kind == "page" else "instagram"
                kept += await file_chat(db, channel, account, item)
    return kept


async def file_lead(db: AsyncSession, value: dict[str, Any]) -> int:
    """One leadgen change, kept once for every company whose connection takes this Page (and
    this form)."""
    from janus_api.sources.ingest import store_event

    page_id = str(value.get("page_id") or "")
    if not page_id.isdigit():
        return 0
    targets = (
        await db.execute(text("SELECT * FROM public.meta_lead_pages(:p)"), {"p": page_id})
    ).all()
    kept = 0
    for target in targets:
        await set_context(db, tenant_id=int(target.tenant_id))
        plugin = await db.get(PluginConnection, int(target.plugin_connection_id))
        page = await db.scalar(
            select(MetaPage).where(
                MetaPage.plugin_connection_id == int(target.plugin_connection_id),
                MetaPage.page_id == page_id,
            )
        )
        if plugin is None or page is None:
            continue
        payload = meta_leads.notification(value, page)
        if payload is None or not meta_leads.wanted(page, str(payload.get("form_id") or "")):
            continue
        source = await db.scalar(
            select(SourceConnection).where(
                SourceConnection.plugin_connection_id == plugin.id,
                SourceConnection.kind == "webhook",
                SourceConnection.status == "connected",
            )
        )
        if source is None:
            continue
        body = json.dumps(payload, ensure_ascii=False).encode()
        await store_event(
            db,
            source,
            payload,
            body,
            meta_leads.event_key(str(payload["leadgen_id"])),
            strict_payload=False,
        )
        kept += 1
    return kept


def chat_kind(item: dict[str, Any]) -> tuple[str, str] | None:
    """(event kind, identity for deduplication) of one messaging item, or None to skip it."""
    message = item.get("message")
    if isinstance(message, dict):
        mid = message.get("mid")
        if not isinstance(mid, str) or not mid or message.get("is_deleted"):
            return None
        return ("meta_echo" if message.get("is_echo") else "meta_message"), mid
    if isinstance(item.get("postback"), dict):
        sender = as_dict(item.get("sender"))
        return "meta_message", f"postback:{sender.get('id')}:{item.get('timestamp')}"
    for name in ("read", "delivery"):
        receipt = item.get(name)
        if isinstance(receipt, dict):
            return "meta_receipt", f"{name}:{json.dumps(receipt, sort_keys=True)[:400]}"
    return None


async def file_chat(db: AsyncSession, channel: str, account: str, item: dict[str, Any]) -> int:
    from janus_api.sources.ingest import store_event

    if not account.isdigit():
        return 0
    found = chat_kind(item)
    if found is None:
        return 0
    kind, identity = found
    owner = (
        await db.execute(
            text("SELECT * FROM public.meta_chat_account(:a)"),
            {"a": meta_chat.account_key(channel, account)},
        )
    ).first()
    if owner is None:
        return 0  # A Page or account that is not (or no longer) in Janus.
    await set_context(db, tenant_id=int(owner.tenant_id))
    source = await db.get(SourceConnection, int(owner.connection_id))
    if source is None or source.status != "connected":
        return 0
    event: dict[str, object] = {"kind": kind, "channel": channel, "item": item}
    await store_event(
        db,
        source,
        event,
        json.dumps(event, ensure_ascii=False).encode(),
        f"meta:{kind}:" + hashlib.sha256(identity.encode()).hexdigest(),
        strict_payload=False,
    )
    return 1
