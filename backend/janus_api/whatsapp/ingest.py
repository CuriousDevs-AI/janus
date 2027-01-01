import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core import blobstore
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError, ProcessingError
from janus_api.core.security import digest, now
from janus_api.core.tenancy import set_context
from janus_api.crm.crm_workspace import ensure_default_crm
from janus_api.crm.models import Contact, Lead
from janus_api.crm.service import capture, normalize_phone
from janus_api.org.service import active_member
from janus_api.plugins.providers import meta_chat, meta_graph
from janus_api.plugins.providers.meta_webhook import MAX_BODY
from janus_api.sources.ingest import MAX_PAYLOAD, parse_json, read_body, store_event
from janus_api.sources.models import IngestReceipt, RawEvent, SourceConnection
from janus_api.whatsapp import automation, identity, phone_app, providers
from janus_api.whatsapp.models import ChatMedia, Conversation, Message, WhatsAppConnection
from janus_api.whatsapp.providers import email as email_provider
from janus_api.whatsapp.providers.cloud import NUMBER_FIELDS, parse_cloud_webhook
from janus_api.whatsapp.routing import (
    CLOSED_STAGES,
    answered,
    assign,
    available,
    notify,
    pick,
    system_event,
)
from janus_api.whatsapp.service import get_or_create_conversation

# What a customer types to stop or restart messages (Meta's own STOP handling only covers
# marketing templates). Matched on the whole message, any case.
STOP_WORDS = {"stop", "unsubscribe", "stop all", "band karo", "band kar do", "बंद करो", "बंद"}
START_WORDS = {"start", "unstop", "subscribe", "shuru karo", "शुरू करो"}


async def resolve(db: AsyncSession, key: str) -> tuple[SourceConnection, WhatsAppConnection]:
    tenant_id = await db.scalar(text("SELECT public.whatsapp_tenant(:key)"), {"key": key})
    if not tenant_id:
        raise ApiError("not_found", "WhatsApp callback not found.", 404)
    await set_context(db, tenant_id=int(tenant_id))
    source = (
        await db.scalars(
            select(SourceConnection).where(
                SourceConnection.public_key == key, SourceConnection.kind == "oauth"
            )
        )
    ).one()
    account = (
        await db.scalars(
            select(WhatsAppConnection).where(
                WhatsAppConnection.tenant_id == source.tenant_id,
                WhatsAppConnection.connection_id == source.id,
            )
        )
    ).one()
    return source, account


async def verify(db: AsyncSession, key: str, request: Request) -> str:
    source, account = await resolve(db, key)
    supplied = request.query_params.get("hub.verify_token", "")
    challenge = request.query_params.get("hub.challenge", "")
    if (
        request.query_params.get("hub.mode") != "subscribe"
        or not supplied
        or len(challenge) > 256
        or not challenge
        or not hmac.compare_digest(digest(supplied), account.verify_token_hash)
    ):
        raise ApiError("invalid_verification", "Invalid WhatsApp verification.", 403)
    account.webhook_verified_at = now()
    source.status = "connected"
    from janus_api.plugins.service import sync_number

    await sync_number(db, account)
    return challenge


async def receive(db: AsyncSession, key: str, request: Request) -> None:
    """A webhook on one number's own address: its provider checks it is genuine and turns it
    into Cloud API shapes, which are stored for the worker in one go."""
    source, account = await resolve(db, key)
    if account.channel == "email":
        await receive_email(db, source, account, request)
        return
    body = await read_body(request, MAX_BODY if account.provider == "meta" else MAX_PAYLOAD)
    headers = {k.lower(): v for k, v in request.headers.items()}
    values = providers.get(account.provider).inbound(providers.account_for(account), body, headers)
    if source.status != "connected":
        raise ApiError("whatsapp_not_ready", "Verify the WhatsApp callback first.", 409)
    await store_values(db, source, values)


MAX_EMAIL = 25 * 1024 * 1024


async def receive_email(
    db: AsyncSession, source: SourceConnection, account: WhatsAppConnection, request: Request
) -> None:
    """Mail forwarded to this mailbox's secret address (raw MIME or Postmark JSON). Files are
    saved now, so the stored event stays small; the worker files the mail like a chat message."""
    if source.status != "connected":
        raise ApiError("whatsapp_not_ready", "This mailbox is disconnected.", 409)
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_EMAIL:
            raise ApiError("payload_too_large", "Emails up to 25 MB are accepted.", 413)
    parsed = email_provider.parse(bytes(raw), request.headers.get("content-type", ""))
    await store_email(db, source, account, parsed)


async def store_email(
    db: AsyncSession,
    source: SourceConnection,
    account: WhatsAppConnection,
    parsed: email_provider.ParsedEmail,
) -> bool:
    """One email for this mailbox's chats, however it arrived (forwarded, IMAP, Microsoft 365,
    Gmail). Kept once per Message-ID; False when it is not filed (our own mail coming back)."""
    own = account.provider_config.get("from_address", "").lower()
    if parsed.sender == own:
        return False  # Our own mail coming back (a loop or a copy): never filed as the customer's.
    files = []
    for attachment in parsed.attachments[:10]:
        key = f"chat-in/{source.tenant_id}/{uuid.uuid4().hex}"
        await blobstore.put(key, attachment.data)
        files.append(
            {
                "key": key,
                "filename": attachment.filename,
                "mime": attachment.mime,
                "size": len(attachment.data),
                "sha256": hashlib.sha256(attachment.data).hexdigest(),
            }
        )
    item: dict[str, object] = {
        "id": parsed.message_id,
        "from": parsed.sender,
        "name": parsed.name,
        "subject": parsed.subject,
        "text": parsed.text,
        "timestamp": parsed.sent_at,
        "in_reply_to": parsed.in_reply_to,
        "references": parsed.references,
        "automatic": parsed.automatic,
        "attachments": files,
    }
    if parsed.in_reply_to:
        item["context"] = {"id": parsed.in_reply_to}
    event: dict[str, object] = {"kind": "email", "item": item}
    await store_event(
        db,
        source,
        event,
        json.dumps(event, ensure_ascii=False).encode(),
        "email:" + hashlib.sha256(parsed.message_id.encode()).hexdigest(),
        strict_payload=False,
    )
    return True


async def verify_app(request: Request) -> str:
    """Meta's check of the app-level callback (Embedded Signup numbers share it)."""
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
        raise ApiError("invalid_verification", "Invalid WhatsApp verification.", 403)
    return challenge


async def receive_app(db: AsyncSession, request: Request) -> None:
    """One callback for every company connected through our Meta app (Embedded Signup). The
    signature is our app's; each change is filed under the company that owns its number."""
    body = await read_body(request, MAX_BODY)
    secret = get_settings().meta_secret
    if not secret:
        raise ApiError("embedded_signup_unavailable", "Meta app is not configured.", 503)
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(
        expected.encode(), request.headers.get("X-Hub-Signature-256", "").encode()
    ):
        raise ApiError("invalid_signature", "Invalid WhatsApp signature.", 401)
    await file_app_payload(db, parse_json(body))


async def file_app_payload(db: AsyncSession, payload: dict[str, Any]) -> None:
    """A signed WhatsApp Business Account webhook from our app, filed per number's company
    (also reached through the one Meta app callback, /v1/ingest/meta)."""
    by_phone: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for field, value in parse_cloud_webhook(payload, "", ""):
        metadata = value.get("metadata")
        phone = metadata.get("phone_number_id") if isinstance(metadata, dict) else None
        if isinstance(phone, str):  # Template news has no number: _file_account_news.
            by_phone.setdefault(phone, []).append((field, value))
    for phone, values in by_phone.items():
        owner = (
            await db.execute(
                text("SELECT * FROM public.whatsapp_number_for_phone(:p)"), {"p": phone}
            )
        ).first()
        if owner is None:
            continue  # A number that left Janus; Meta keeps sending until unsubscribed.
        await set_context(db, tenant_id=int(owner.tenant_id))
        source = await db.get(SourceConnection, int(owner.connection_id))
        if source is None or source.status != "connected":
            continue
        await store_values(db, source, values)
    await _file_account_news(db, payload)


async def _file_account_news(db: AsyncSession, payload: dict[str, Any]) -> None:
    """News about the account itself, and template approvals, rejections and quality, name only the
    WhatsApp Business Account: each company with a number on it gets them."""
    from janus_api.channels.webhooks import route_webhook_change

    entries = payload.get("entry")
    for entry in entries if isinstance(entries, list) else []:
        changes = entry.get("changes") if isinstance(entry, dict) else None
        news = [
            (
                str(change.get("field")),
                change["value"],
                phone_app.account_of(entry, change["value"])
                if change.get("field") == "account_update"
                else str(entry.get("id")),
            )
            for change in (changes if isinstance(changes, list) else [])
            if isinstance(change, dict)
            and change.get("field") not in NUMBER_FIELDS
            and isinstance(change.get("value"), dict)
            and "metadata" not in change["value"]
        ]
        for field, value, waba_id in news:
            owners = (
                await db.execute(
                    text("SELECT * FROM public.whatsapp_accounts_of(:w)"), {"w": waba_id}
                )
            ).all()
            for owner in owners:
                tenant_id = int(owner.tenant_id)
                await set_context(db, tenant_id=tenant_id)
                if field == "account_update":
                    await phone_app.apply_account_update(
                        db, tenant_id, waba_id, value, entry.get("time")
                    )
                else:
                    await route_webhook_change(db, tenant_id, field, value)
                await db.flush()


async def store_values(
    db: AsyncSession, source: SourceConnection, values: list[tuple[str, dict[str, Any]]]
) -> None:
    for field, value in values:
        if field in ("history", "smb_app_state_sync", "account_update"):
            number = (
                await db.scalars(
                    select(WhatsAppConnection).where(WhatsAppConnection.connection_id == source.id)
                )
            ).one()
            if field == "history":
                await phone_app.apply_history(db, number, value)
            elif field == "smb_app_state_sync":
                await phone_app.apply_contacts(db, source.tenant_id, value)
            else:
                await phone_app.apply_account_update(db, source.tenant_id, number.waba_id, value)
            continue
        if field not in ("messages", "smb_message_echoes"):
            from janus_api.channels.webhooks import route_webhook_change

            await route_webhook_change(db, source.tenant_id, field, value)
            continue
        collections = (
            (("echo", "message_echoes"),)
            if field == "smb_message_echoes"
            else (("message", "messages"), ("status", "statuses"))
        )
        for kind, collection in collections:
            items = value.get(collection, [])
            if not isinstance(items, list):
                raise ApiError("invalid_payload", "Invalid WhatsApp message list.", 422)
            for item in items:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("id"), str)
                    or not 1 <= len(item["id"]) <= 512
                ):
                    raise ApiError("invalid_payload", "WhatsApp message ID is required.", 422)
                identity = (
                    item["id"]
                    if kind != "status"
                    else json.dumps([item["id"], item.get("status"), item.get("timestamp")])
                )
                event: dict[str, object] = {
                    "kind": kind,
                    "item": item,
                    "contacts": value.get("contacts", []),
                }
                event_body = json.dumps(event, ensure_ascii=False).encode()
                await store_event(
                    db,
                    source,
                    event,
                    event_body,
                    f"wa:{kind}:" + hashlib.sha256(identity.encode()).hexdigest(),
                    strict_payload=False,
                )


def event_time(value: object) -> datetime:
    try:
        if not isinstance(value, str) or not value.isdigit():
            raise ValueError
        timestamp = datetime.fromtimestamp(int(value), UTC)
        return min(timestamp, now())
    except (ValueError, OverflowError, OSError) as error:
        raise ProcessingError("invalid_whatsapp_timestamp") from error


async def process_event(db: AsyncSession, event: RawEvent) -> None:
    receipt = await db.get(IngestReceipt, event.receipt_id)
    assert receipt is not None
    item = event.payload.get("item")
    if not isinstance(item, dict):
        raise ProcessingError("invalid_whatsapp_message")
    if event.payload.get("kind") == "status":
        await apply_status(db, receipt.connection_id, item)
        event.result = "delivery_update"
        return
    if event.payload.get("kind") == "echo":
        await apply_echo(db, event, receipt.connection_id, item)
        return
    if event.payload.get("kind") == "meta_echo":
        await meta_chat.apply_echo(db, event, receipt.connection_id, item)
        return
    if event.payload.get("kind") == "meta_receipt":
        await meta_chat.apply_watermark(db, event, receipt.connection_id, item)
        return
    if item.get("type") == "reaction":
        await apply_reaction(db, receipt.connection_id, item, "customer")
        event.result = "reaction"
        return
    if item.get("type") == "system":
        event.result = await apply_account_change(db, event, receipt.connection_id, item)
        return
    is_email = event.payload.get("kind") == "email"
    # Messenger / Instagram Direct: the customer is known by their id on that channel only.
    is_meta = event.payload.get("kind") == "meta_message"
    external_id = ""
    subject: str | None = None
    automatic = False
    # WhatsApp: the customer's user id and username; `from` is missing when they hide their number.
    ident: str | None = None
    username: str | None = None
    hidden = False
    if is_meta:
        sender_info = item.get("sender")
        external_id = str(sender_info.get("id", "")) if isinstance(sender_info, dict) else ""
        message_info = meta_graph.as_dict(item.get("message"))
        mid = message_info.get("mid") or (
            f"postback:{item.get('timestamp')}" if isinstance(item.get("postback"), dict) else None
        )
        if not external_id.isdigit() or not isinstance(mid, str) or not mid:
            raise ProcessingError("invalid_whatsapp_message")
        item = {**item, "id": mid[:512]}
        address, phone, name, media = "", None, "", None
        received_at = meta_chat.event_time(item)
        kind, body = meta_chat.read_message(item)
    elif is_email:
        address = str(item.get("from", "")).strip().lower()
        if "@" not in address or len(address) > 254:
            raise ProcessingError("email_sender_required")
        phone = None
        received_at = event_time(item.get("timestamp"))
        name = str(item.get("name", ""))[:160]
        kind, body, media = "email", str(item.get("text", ""))[:12000], None
        subject = str(item.get("subject", ""))[:500] or None
        automatic = bool(item.get("automatic"))
    else:
        sender = item.get("from")
        ident = identity.user_id(item.get("from_user_id"))
        hidden = not sender
        if hidden and ident is None:
            raise ProcessingError("whatsapp_phone_required")
        if not hidden and (not isinstance(sender, str) or not sender.isdigit()):
            raise ProcessingError("whatsapp_phone_required")
        address = ""
        phone = identity.shared_number(item) if hidden else normalize_phone(f"+{sender}")
        received_at = event_time(item.get("timestamp"))
        name, username = identity.profile(event.payload.get("contacts"), sender, ident)
        kind, body, media = read_content(item)
    account = (
        await db.scalars(
            select(WhatsAppConnection).where(
                WhatsAppConnection.tenant_id == receipt.tenant_id,
                WhatsAppConnection.connection_id == receipt.connection_id,
            )
        )
    ).one()
    # The CRM the number's route named when the message arrived (older events: the number's).
    routed = event.crm_id if event.owner_rule is not None else account.crm_id
    crm_id = routed or await ensure_default_crm(db, event.tenant_id, 0)
    # Same lock as ordinary lead capture: a WhatsApp reply reuses its customer and lead.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"crm:{event.tenant_id}"},
    )
    if is_meta:
        known = await meta_chat.find_contact(db, receipt.connection_id, external_id)
        contact = await db.get(Contact, known) if known else None
    elif is_email:
        contact = await db.scalar(select(Contact).where(Contact.email == address))
    else:
        contact = await identity.find(db, event.tenant_id, phone, ident)
    lead = None
    if contact is not None:
        # The customer's open lead in this number's workspace; when all are won or lost, either a
        # new lead (a new enquiry) or the last one, as the number is set up.
        in_crm = select(Lead).where(Lead.contact_id == contact.id, Lead.crm_id == crm_id)
        lead = await db.scalar(
            in_crm.where(Lead.stage.not_in(CLOSED_STAGES)).order_by(Lead.id.desc()).limit(1)
        )
        if lead is None and account.closed_lead_rule == "reopen":
            lead = await db.scalar(in_crm.order_by(Lead.id.desc()).limit(1))
    if contact is not None and lead is not None:
        contact_id, lead_id, result = contact.id, lead.id, "merged"
        lead.last_activity_at = now()
    elif is_meta:
        if contact is None:
            name = await meta_chat.profile_name(
                account.channel, providers.account_for(account).secret, external_id
            )
            known_id = await meta_chat.new_contact(db, event.tenant_id, name, account.channel)
        else:
            known_id = contact.id
        contact_id, lead_id, result = await capture(
            db,
            event.tenant_id,
            event.receipt_id,
            {"name": name},
            event.owner_id,
            "instagram_dm" if account.channel == "instagram" else "messenger",
            crm_id=crm_id,
            contact_id=known_id,
        )
        if contact is None:
            result = "new_profile"
        lead = await db.get(Lead, lead_id)
        contact = await db.get(Contact, contact_id)
    elif ident is not None and (contact is not None or phone is None):
        # Known by their WhatsApp id, or new and without a number.
        added = contact is None
        if contact is None:
            contact = Contact(
                tenant_id=event.tenant_id,
                name=name or (f"@{username}" if username else "WhatsApp customer"),
                phone_e164=None,
                email=None,
                company="",
            )
            db.add(contact)
            await db.flush()
        contact_id, lead_id, result = await capture(
            db,
            event.tenant_id,
            event.receipt_id,
            {"name": name},
            event.owner_id,
            "whatsapp",
            crm_id=crm_id,
            contact_id=contact.id,
        )
        if added:
            from janus_api.developers.outbound import emit

            result = "new_profile"
            await emit(db, event.tenant_id, "customer.created", {"contact_id": contact_id})
        lead = await db.get(Lead, lead_id)
    else:
        contact_id, lead_id, result = await capture(
            db,
            event.tenant_id,
            event.receipt_id,
            {"email": address, "name": name} if is_email else {"phone": phone or "", "name": name},
            event.owner_id,
            "email" if is_email else "whatsapp",
            crm_id=crm_id,
        )
        lead = await db.get(Lead, lead_id)
        contact = await db.get(Contact, contact_id)
    assert lead is not None and contact is not None
    thread = await get_or_create_conversation(
        db, event.tenant_id, receipt.connection_id, contact_id
    )
    if is_meta and thread.external_id != external_id:
        thread.external_id = external_id
    if account.channel == "whatsapp":
        # A number other than the one saved for them: reply to the account that wrote.
        other = ident is not None and contact.phone_e164 != phone
        await identity.learn(db, thread, ident, username, hidden or other)
    new_chat = thread.last_inbound_at is None
    first = new_chat and thread.assigned_user_id is None
    thread.last_inbound_at = max(thread.last_inbound_at or received_at, received_at)
    thread.last_message_at = max(thread.last_message_at, received_at)
    thread.last_message_body = (
        " · ".join(filter(None, [subject, body]))[:200] or None if is_email else preview(kind, body)
    )
    if subject:
        thread.subject = subject
    thread.unread_count = (thread.unread_count or 0) + 1
    # The customer now waits for an answer; the reply target counts from their first message.
    # An out-of-office or bounce is filed but starts no wait.
    if thread.awaiting_since is None and not automatic:
        thread.awaiting_since = received_at
        target = (
            account.sla_first_minutes
            if thread.first_replied_at is None
            else account.sla_next_minutes
        )
        thread.sla_due_at = received_at + timedelta(minutes=target) if target else None
    media_row = None
    if media is not None:
        media_row = ChatMedia(
            tenant_id=event.tenant_id,
            conversation_id=thread.id,
            direction="inbound",
            provider_media_id=media["id"],
            mime_type=media["mime"],
            filename=media["filename"],
            sha256=media["sha256"],
            status="pending",
        )
        db.add(media_row)
        await db.flush()
    files = []
    for file in item.get("attachments", []) if is_email else []:
        if not isinstance(file, dict) or not str(file.get("key", "")).startswith("chat-in/"):
            continue
        stored = ChatMedia(
            tenant_id=event.tenant_id,
            conversation_id=thread.id,
            direction="inbound",
            mime_type=str(file.get("mime", ""))[:120],
            filename=str(file.get("filename", ""))[:255],
            size_bytes=int(file.get("size") or 0),
            sha256=str(file.get("sha256", ""))[:64] or None,
            storage_key=str(file["key"])[:500],
            status="stored",
        )
        db.add(stored)
        files.append(stored)
    if files:
        await db.flush()
        media_row = files[0]
    payload = {k: v for k, v in item.items() if k != "attachments"} if is_email else item
    db.add(
        Message(
            tenant_id=event.tenant_id,
            connection_id=receipt.connection_id,
            conversation_id=thread.id,
            direction="inbound",
            kind=kind,
            body=body[:12000],
            payload=payload,
            provider_id=item["id"],
            status="received",
            created_at=received_at,
            media_id=media_row.id if media_row else None,
            reply_to_id=await quoted(db, thread.id, item),
            subject=subject,
        )
    )
    # Further attachments each get a line of their own (one file per message in the thread).
    for extra in files[1:]:
        db.add(
            Message(
                tenant_id=event.tenant_id,
                connection_id=receipt.connection_id,
                conversation_id=thread.id,
                direction="inbound",
                kind="email",
                body="",
                payload={"attachment_of": item["id"]},
                provider_id=f"{item['id']}#{extra.id}",
                status="received",
                created_at=received_at,
                media_id=extra.id,
            )
        )
    await db.flush()
    if thread.lead_id != lead.id:
        if thread.lead_id is not None:
            system_event(db, thread, "New enquiry: a new lead was created", "lead", lead=lead.id)
        thread.lead_id, thread.crm_id = lead.id, lead.crm_id
    word = " ".join(body.casefold().split()).strip(".!") if kind == "text" else ""
    if word in STOP_WORDS and thread.opted_out_at is None:
        from janus_api.privacy import consent as consent_log

        # Sequences are stopped by their own STOP check; only the log is written here.
        await consent_log.record_consent(
            db,
            contact,
            "whatsapp",
            "withdrawn",
            "whatsapp",
            note="Sent STOP",
            stop_sequences=False,
        )
        thread.opted_out_at = now()
        contact.whatsapp_opt_in = False
        contact.consent_source, contact.consent_updated_at = "whatsapp_stop", now()
        system_event(
            db,
            thread,
            "The customer opted out (sent STOP). Messages are blocked until they write START.",
            "opt_out",
        )
    elif word in START_WORDS and thread.opted_out_at is not None:
        from janus_api.privacy import consent as consent_log

        await consent_log.record_consent(
            db, contact, "whatsapp", "granted", "whatsapp", note="Sent START"
        )
        thread.opted_out_at = None
        contact.whatsapp_opt_in = True
        contact.consent_source, contact.consent_updated_at = "whatsapp_start", now()
        system_event(db, thread, "The customer opted back in (sent START)", "opt_in")
    reopened = thread.status in ("closed", "snoozed")
    if reopened:
        system_event(
            db,
            thread,
            "Reopened: the customer wrote again"
            if thread.status == "closed"
            else "Snooze ended early: the customer wrote",
            "reopened",
        )
        thread.status, thread.snoozed_until = "open", None
        thread.closed_reason = thread.closed_at = None
    elif thread.status == "pending":
        thread.status = "open"  # The customer answered what we were waiting on.
    current = thread.assigned_user_id
    keep = current is not None and (
        await active_member(db, event.tenant_id, current)
        if not reopened
        else await available(db, event.tenant_id, current)
    )
    if not keep and (current is not None or first or reopened):
        new_lead = result != "merged"
        user_id, how, keyword = await pick(db, account, thread, lead, body, new_lead=new_lead)
        await assign(db, thread, user_id, how, keyword=keyword, lead=lead, new_lead=new_lead)
        if user_id is None:
            who = contact.name or contact.phone_e164 or contact.email
            fallback = account.fallback_user_id or event.owner_id
            if fallback is not None:
                notify(
                    event.tenant_id,
                    [fallback],
                    {
                        "title": "A chat is waiting in Unassigned",
                        "body": f"{who}: {body}",
                        "url": f"/inbox?c={thread.id}",
                        "tag": f"chat-{thread.id}",
                    },
                    kind="customer_waiting",
                )
    elif current is not None:
        notify(
            event.tenant_id,
            [current],
            {
                "title": contact.name or contact.phone_e164 or contact.email or "Customer",
                "body": body,
                "url": f"/inbox?c={thread.id}",
                "tag": f"chat-{thread.id}",
            },
            kind="customer_waiting",
        )
    # Workflows: a new chat, each customer message, an opt-out (never for auto-replies).
    if new_chat:
        await automation.fire(db, thread, "chat_started", text=body)
    if not automatic:
        await automation.fire(db, thread, "chat_message", text=body)
    if thread.opted_out_at is not None and word in STOP_WORDS:
        await automation.fire(db, thread, "chat_opted_out", text=body)
    event.contact_id, event.lead_id, event.result = contact_id, lead_id, result


MEDIA_TYPES = {"image", "video", "audio", "document", "sticker"}
PREVIEW = {
    "image": "📷 Photo",
    "video": "🎥 Video",
    "audio": "🎤 Voice message",
    "document": "📄 Document",
    "sticker": "Sticker",
    "location": "📍 Location",
    "contacts": "👤 Contact",
}


def read_content(item: dict[str, object]) -> tuple[str, str, dict[str, str | None] | None]:
    """(type, text to show, media to fetch) for one WhatsApp message of any type."""
    kind = str(item.get("type", "unknown"))[:30]
    content = item.get(kind, {})
    body = ""
    media: dict[str, str | None] | None = None
    if kind == "contacts" and isinstance(content, list):
        people = []
        for person in content[:5]:
            if not isinstance(person, dict):
                continue
            name = person.get("name", {})
            phones = person.get("phones", [])
            label = str(name.get("formatted_name", "")) if isinstance(name, dict) else ""
            number = (
                str(phones[0].get("phone", ""))
                if isinstance(phones, list) and phones and isinstance(phones[0], dict)
                else ""
            )
            people.append(" ".join(filter(None, [label, number])))
        body = "\n".join(people)
    elif isinstance(content, dict):
        if kind == "text":
            body = str(content.get("body", ""))
        elif kind == "button":
            body = str(content.get("text", ""))
        elif kind == "interactive":
            reply = content.get("button_reply") or content.get("list_reply")
            if isinstance(reply, dict):
                body = str(reply.get("title", ""))
        elif kind == "location":
            place = " · ".join(
                str(content.get(k, "")) for k in ("name", "address") if content.get(k)
            )
            body = f"{place}\n{content.get('latitude')},{content.get('longitude')}".strip()
        else:
            body = str(content.get("caption", ""))
        if kind in MEDIA_TYPES and isinstance(content.get("id"), str):
            media = {
                "id": str(content["id"])[:200],
                "mime": str(content.get("mime_type", ""))[:120],
                "filename": str(content.get("filename", ""))[:255],
                "sha256": str(content["sha256"])[:64] if content.get("sha256") else None,
            }
    if not body and kind not in MEDIA_TYPES:
        body = f"[{kind} message received; this message type cannot be displayed yet]"
    return kind, body, media


def preview(kind: str, body: str) -> str | None:
    """The line shown in the chat list."""
    label = PREVIEW.get(kind)
    if label and kind not in ("location", "contacts"):
        return f"{label}{': ' + body if body else ''}"[:200]
    if label:
        return label
    return body[:200] if body else None


async def quoted(db: AsyncSession, conversation_id: int, item: dict[str, object]) -> int | None:
    """Our id for the message the customer replied to, if it is in this chat."""
    context = item.get("context")
    target = context.get("id") if isinstance(context, dict) else None
    if not isinstance(target, str):
        return None
    found: int | None = await db.scalar(
        select(Message.id).where(
            Message.conversation_id == conversation_id, Message.provider_id == target
        )
    )
    return found


async def apply_reaction(
    db: AsyncSession, connection_id: int, item: dict[str, object], side: str
) -> None:
    """A reaction changes the message it reacts to; an empty emoji takes it back."""
    reaction = item.get("reaction")
    if not isinstance(reaction, dict) or not isinstance(reaction.get("message_id"), str):
        return
    target = await db.scalar(
        select(Message)
        .where(
            Message.connection_id == connection_id,
            Message.provider_id == reaction["message_id"],
        )
        .with_for_update()
    )
    if target is None:
        return
    emoji = str(reaction.get("emoji") or "")[:16]
    current = dict(target.reactions or {})
    if emoji:
        current[side] = emoji
    else:
        current.pop(side, None)
    target.reactions = current


async def apply_echo(
    db: AsyncSession, event: RawEvent, connection_id: int, item: dict[str, object]
) -> None:
    """A message the business typed in the WhatsApp Business app: shown as ours, never resent,
    and it counts as answering the customer."""
    ident = identity.user_id(item.get("to_user_id"))
    phone = identity.phone_of(item.get("to"))
    if phone is None and ident is None:
        raise ProcessingError("whatsapp_phone_required")
    if await db.scalar(
        select(Message.id).where(
            Message.connection_id == connection_id, Message.provider_id == item["id"]
        )
    ):
        event.result = "duplicate"
        return
    contact = await identity.find(db, event.tenant_id, phone, ident)
    if contact is None:  # A chat that started on the phone before Janus: nothing to attach to.
        event.result = "ignored"
        return
    thread = await get_or_create_conversation(db, event.tenant_id, connection_id, contact.id)
    _, username = identity.profile(event.payload.get("contacts"), item.get("to"), ident)
    await identity.learn(db, thread, ident, username, phone is None)
    sent_at = event_time(item.get("timestamp"))
    if item.get("type") == "reaction":
        await apply_reaction(db, connection_id, item, "team")
        event.result = "reaction"
        return
    kind, body, media = read_content(item)
    media_row = None
    if media is not None:
        media_row = ChatMedia(
            tenant_id=event.tenant_id,
            conversation_id=thread.id,
            direction="inbound",
            provider_media_id=media["id"],
            mime_type=media["mime"],
            filename=media["filename"],
            sha256=media["sha256"],
            status="pending",
        )
        db.add(media_row)
        await db.flush()
    db.add(
        Message(
            tenant_id=event.tenant_id,
            connection_id=connection_id,
            conversation_id=thread.id,
            direction="outbound",
            kind=kind,
            body=body[:12000],
            payload=item,
            provider_id=item["id"],
            status="sent",
            source="phone",
            created_at=sent_at,
            media_id=media_row.id if media_row else None,
            reply_to_id=await quoted(db, thread.id, item),
        )
    )
    thread.last_message_at = max(thread.last_message_at, sent_at)
    thread.last_message_body = preview(kind, body)
    answered(thread, sent_at)
    event.contact_id, event.result = contact.id, "echo"


async def apply_account_change(
    db: AsyncSession, event: RawEvent, connection_id: int, item: dict[str, object]
) -> str:
    """The customer changed their phone number: WhatsApp gives them a new user id, and the new
    number when it may be shown (user_changed_number) or not (user_changed_user_id)."""
    news = item.get("system")
    if not isinstance(news, dict) or news.get("type") not in (
        "user_changed_number",
        "user_changed_user_id",
    ):
        return "ignored"
    before = identity.user_id(news.get("previous_user_id"))
    ident = identity.user_id(news.get("user_id")) or identity.user_id(item.get("from_user_id"))
    number = identity.phone_of(news.get("wa_id")) if news["type"] == "user_changed_number" else None
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"crm:{event.tenant_id}"},
    )
    contact = await identity.by_user_id(db, event.tenant_id, before) if before else None
    if contact is None:
        old = identity.phone_of(item.get("from"))
        contact = await identity.find(db, event.tenant_id, old, None) if old else None
    if contact is None:
        return "ignored"
    threads = list(
        await db.scalars(
            select(Conversation)
            .join(
                WhatsAppConnection,
                WhatsAppConnection.connection_id == Conversation.connection_id,
            )
            .where(Conversation.contact_id == contact.id, WhatsAppConnection.channel == "whatsapp")
            .order_by(Conversation.id)
            .with_for_update(of=Conversation)
        )
    )
    known = number is not None and contact.phone_e164 == number
    words = "The customer changed their phone number on WhatsApp"
    if number is None:
        words += " and has not shared the new one. Replies here still reach them."
    elif known:
        words += "."
    else:
        taken = await identity.find(db, event.tenant_id, number, None)
        if taken is None:
            await identity.save_number(db, contact, number)
            words += ". Janus saved the new number."
        else:
            await identity.suggest_merge(db, event.tenant_id, contact.id, taken.id)
            words += ". Another customer already has the new number: see Duplicates."
    for thread in threads:
        # The id is the same on every number of one business portfolio, so only chats that had
        # the old one (or none yet, on the number this came to) take the new one.
        if thread.external_id == before or thread.connection_id == connection_id:
            await identity.learn(db, thread, ident, hidden=number is None)
        if thread.connection_id == connection_id and not known:
            system_event(db, thread, words, "number_changed")
    await db.flush()
    event.contact_id = contact.id
    return "number_changed"


async def apply_status(db: AsyncSession, connection_id: int, item: dict[str, object]) -> None:
    status = item.get("status")
    if status not in {"sent", "delivered", "read", "failed"}:
        return
    callback = item.get("biz_opaque_callback_data")
    # A provider that answered the send with an id of its own (Gupshup) names it here.
    sent_as = item.get("sent_as")
    ids = [i for i in (item["id"], sent_as) if isinstance(i, str) and i]
    query = select(Message).where(
        Message.connection_id == connection_id, Message.direction == "outbound"
    )
    if isinstance(callback, str) and callback:
        query = query.where(Message.callback_token == callback)
    else:
        query = query.where(Message.provider_id.in_(ids))
    message = await db.scalar(query.with_for_update())
    if message is None:  # Messages sent outside Janus are not part of our outbox.
        return
    # "local:…" is our own placeholder where a provider answered without an id (WATI templates).
    if (
        message.provider_id
        and not message.provider_id.startswith("local:")
        and message.provider_id not in ids
    ):
        raise ProcessingError("whatsapp_message_id_conflict")
    # A message sent to a user id has no number to compare.
    recipient, sent_to = item.get("recipient_id"), message.payload.get("to")
    if recipient and sent_to and recipient != sent_to:
        raise ProcessingError("whatsapp_recipient_conflict")
    ident = identity.user_id(item.get("recipient_user_id"))
    if ident and sent_to:
        # The first time we learn the id of someone we wrote to by number: if they later hide the
        # number, their message still finds them.
        thread = await db.get(Conversation, message.conversation_id)
        if thread is not None and thread.external_id is None:
            await identity.learn(db, thread, ident)
    timestamp = event_time(item.get("timestamp"))
    message.provider_id = str(item["id"])
    rank = {"failed": 1, "sent": 1, "delivered": 2, "read": 3}
    if status == "failed":
        if message.status in {"delivered", "read"} or (
            message.status_at and timestamp < message.status_at
        ):
            return
        errors = item.get("errors")
        code = (
            errors[0].get("code")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict)
            else None
        )
        message.error_code = f"meta_{code}" if isinstance(code, int) else "meta_delivery_failed"
    elif rank[str(status)] <= rank.get(message.status, 0):
        return
    else:
        message.error_code = None
    message.status, message.status_at = str(status), timestamp
