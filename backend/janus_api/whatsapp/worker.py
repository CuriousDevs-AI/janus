import hashlib
import hmac
from datetime import timedelta

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.backup import sandbox
from janus_api.core import blobstore
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.org.service import membership
from janus_api.plugins.providers import meta_chat
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp import providers
from janus_api.whatsapp.models import ChatMedia, Conversation, Message, WhatsAppConnection

# What each kind of message needs from the number's provider.
CAPABILITY = {
    "template": "templates",
    "reaction": "reactions",
    "text": "session",
    "email": "session",
}
CAPABILITY.update({k: "media" for k in ("image", "video", "audio", "document")})

# Meta's "slow down" answers (rate, pair rate and throughput limits): nothing was sent.
SLOW_DOWN = {"meta_130429", "meta_131056", "meta_80007", "meta_4", "meta_131048"}
MAX_ATTEMPTS = 5


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_whatsapp_message()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        message = await db.get(Message, claim.id)
        assert message is not None
        if message.status == "sending":
            # A crash after handing the request to Meta is ambiguous. Never resend automatically.
            message.status, message.error_code = "unknown", "send_result_unknown"
            return True
        account = (
            await db.scalars(
                select(WhatsAppConnection).where(
                    WhatsAppConnection.tenant_id == message.tenant_id,
                    WhatsAppConnection.connection_id == message.connection_id,
                )
            )
        ).one()
        thread = await db.get(Conversation, message.conversation_id)
        assert thread is not None
        try:
            # A sandbox company never sends to customers (backup/sandbox.py).
            if await sandbox.is_sandbox(db, claim.tenant_id):
                raise ApiError(sandbox.CODE, sandbox.NOT_SENT)
            if account.provider in ("meta", "meta_es") and not get_settings().meta_graph_version:
                raise ApiError("meta_not_configured", "WhatsApp is not configured on this worker.")
            needed = CAPABILITY.get(message.kind, "session")
            if needed not in providers.capabilities(account.provider):
                raise ApiError("provider_unsupported", "This number's provider cannot send that.")
            status = await db.scalar(
                select(SourceConnection.status).where(SourceConnection.id == message.connection_id)
            )
            if status != "connected" or not account.webhook_verified_at:
                raise ApiError("whatsapp_not_ready", "Connection is not ready.")
            if message.sender_id is None:
                raise ApiError("sender_inactive", "Sender is missing.")
            _, role = await membership(db, message.sender_id, claim.tenant_id)
            if "leads:write" not in role.permissions:
                raise ApiError("sender_forbidden", "Sender no longer has send permission.")
            if account.channel in meta_chat.CHANNELS:
                # Messenger / Instagram: re-checked at send time; the tag follows the clock.
                message.payload = {
                    **message.payload,
                    **{"messaging_type": "RESPONSE", "tag": None},
                    **meta_chat.reply_mode(account.channel, thread.last_inbound_at),
                }
            elif message.kind in ("text", "contact_request") and (
                thread.last_inbound_at is None
                or thread.last_inbound_at + timedelta(hours=24) <= now()
            ):
                raise ApiError("template_required", "The reply window has closed.")
            creds = providers.account_for(account)
        except ApiError as error:
            message.status, message.error_code = "failed", error.code
            return True
        upload: tuple[str, str, str] | None = None
        part = message.payload.get(message.kind)
        # Files go to the provider at send time (WhatsApp) or into the mail itself (email).
        if message.media_id and (
            message.kind == "email" or (isinstance(part, dict) and not part.get("id"))
        ):
            media = await db.get(ChatMedia, message.media_id)
            if media is None or not media.storage_key:
                message.status, message.error_code = "failed", "media_missing"
                return True
            upload = (media.storage_key, media.mime_type, media.filename)
        if message.kind == "email":
            # Open and click tracking, when the company, the customer and the email allow it.
            from janus_api.crm import email_tracking

            await email_tracking.prepare(db, message, thread, account)
        message.status, message.started_at = "sending", now()
        message.attempts = (message.attempts or 0) + 1
        attempts = message.attempts
        tenant_id, message_id = claim.tenant_id, message.id
        payload = dict(message.payload)
        provider = providers.get(account.provider)
        routed = account.routing_status
    # Commit the claim BEFORE the network request. A worker restart cannot duplicate a send.
    provider_id = None
    status = "unknown"
    error_code: str | None = "send_result_unknown"
    retry_at = None
    try:
        file = None
        if upload is not None:
            key, mime, filename = upload
            try:
                file = providers.Upload(await blobstore.get(key), mime, filename)
            except OSError as error:
                raise ApiError("media_missing", "The file is no longer stored.", 422) from error
        # Uploading is safe to repeat: until the message itself is sent nothing reached anyone.
        result = await provider.send(creds, payload, file)
        payload = result.payload
        if result.provider_id:
            provider_id, status, error_code = result.provider_id, "accepted", None
    except ApiError as error:
        error_code = error.code
        status = "unknown" if error.status >= 500 else "failed"
        if error.code in SLOW_DOWN and attempts < MAX_ATTEMPTS:
            # Meta asked us to slow down: nothing was sent, so try again later.
            status, retry_at = "queued", now() + timedelta(seconds=min(900, 30 * 2**attempts))
        elif error.code in ("media_upload_failed", "media_missing"):
            status = "failed"  # The file never left us; the agent can retry.
    except Exception:
        # Timeouts / lost responses do not prove failure; wait for a signed status webhook.
        pass
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        message = await db.scalar(select(Message).where(Message.id == message_id).with_for_update())
        assert message is not None
        if provider_id:
            if message.provider_id and message.provider_id != provider_id:
                raise RuntimeError("WhatsApp provider ID mismatch")
            message.provider_id = provider_id
        # Keep the uploaded file's id so a later retry does not upload it again.
        message.payload = payload
        # 131070: the business routes this number's replies to another provider. A later
        # accepted send means they changed it back.
        routing = "not_routed" if error_code == "meta_131070" else "ok" if provider_id else None
        if routing is not None and routing != routed:
            await db.execute(
                update(WhatsAppConnection)
                .where(WhatsAppConnection.connection_id == message.connection_id)
                .values(routing_status=routing)
            )
        # A signed webhook may already have advanced the delivery status.
        if message.status in {"sending", "unknown"}:
            message.status, message.error_code = status, error_code
            message.retry_at = retry_at
        record(
            db,
            "whatsapp.send_attempted",
            tenant_id=tenant_id,
            details={
                "message_id": message_id,
                "requested_by": message.sender_id,
                "status": message.status,
                "error_code": message.error_code,
            },
        )
    return True


async def wake_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Brings one snoozed chat back when its time comes; False when none is due."""
    from janus_api.whatsapp.routing import notify, system_event

    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_snoozed_chat()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        thread = await db.get(Conversation, claim.id)
        assert thread is not None
        thread.status, thread.snoozed_until = "open", None
        system_event(db, thread, "Snooze ended: back in the inbox", "reopened")
        await db.flush()
        if thread.assigned_user_id is not None:
            notify(
                claim.tenant_id,
                [thread.assigned_user_id],
                {
                    "title": "A snoozed chat is back",
                    "body": thread.last_message_body or "",
                    "url": f"/inbox?c={thread.id}",
                    "tag": f"chat-{thread.id}",
                },
            )
    return True


async def prune_events(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as db, db.begin():
        return int(await db.scalar(text("SELECT public.prune_chat_events()")) or 0)


async def fetch_media_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Downloads one inbound file into our storage (Meta's links expire)."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_chat_media()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        media = await db.get(ChatMedia, claim.id)
        assert media is not None
        thread = await db.get(Conversation, media.conversation_id)
        assert thread is not None
        account = (
            await db.scalars(
                select(WhatsAppConnection).where(
                    WhatsAppConnection.tenant_id == thread.tenant_id,
                    WhatsAppConnection.connection_id == thread.connection_id,
                )
            )
        ).one()
        media.attempts = (media.attempts or 0) + 1
        try:
            if not media.provider_media_id:
                raise ApiError("media_missing", "No media id.", 422)
            data, mime, sha = await providers.get(account.provider).download_media(
                providers.account_for(account), media.provider_media_id
            )
            digest = hashlib.sha256(data).hexdigest()
            expected = media.sha256 or sha
            if expected and not hmac.compare_digest(expected, digest):
                raise ApiError("media_checksum", "The file did not match its checksum.", 422)
            media.storage_key = f"chat/{media.tenant_id}/{media.conversation_id}/{media.id}"
            await blobstore.put(media.storage_key, data)
            media.mime_type = media.mime_type or mime
            media.size_bytes, media.sha256, media.status = len(data), digest, "stored"
            media.error_code = None
        except ApiError as error:
            media.error_code = error.code
            # Too large or tampered never improves; anything else gets three tries.
            if error.code in ("media_too_large", "media_checksum") or media.attempts >= 3:
                media.status = "failed"
        # Touch the message so open chats refresh and show the file.
        await db.execute(
            text("UPDATE whatsapp_messages SET media_id = media_id WHERE media_id = :id"),
            {"id": media.id},
        )
    return True


async def reassign_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Gives a waiting customer to someone else when their person has not answered in time."""
    from janus_api.crm.models import Lead
    from janus_api.whatsapp.routing import assign, name_of, pick, system_event

    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_unanswered_chat()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        thread = await db.get(Conversation, claim.id)
        assert thread is not None
        account = (
            await db.scalars(
                select(WhatsAppConnection).where(
                    WhatsAppConnection.tenant_id == thread.tenant_id,
                    WhatsAppConnection.connection_id == thread.connection_id,
                )
            )
        ).one()
        before = thread.assigned_user_id
        minutes = account.reassign_minutes
        lead = await db.get(Lead, thread.lead_id) if thread.lead_id else None
        # Pick as for a new chat, but the lead's owner only if that is someone else.
        candidate_lead = lead if lead is not None and lead.owner_id != before else None
        body = thread.last_message_body or ""
        user_id, how, keyword = await pick(db, account, thread, candidate_lead, body)
        thread.reassigned_at = now()
        if user_id is None or user_id == before:
            return True  # Nobody else is free; try again after another wait.
        who = await name_of(db, before)
        system_event(
            db,
            thread,
            f"{who} did not reply within {minutes} min; reassigning",
            "reassigned",
            before=before,
        )
        await assign(db, thread, user_id, how, keyword=keyword, lead=None)
    return True


async def sla_alert_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Tells the assignee (or the fallback person) once when a reply is overdue."""
    from janus_api.whatsapp.routing import notify, system_event

    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_sla_breach()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        thread = await db.get(Conversation, claim.id)
        assert thread is not None
        account = (
            await db.scalars(
                select(WhatsAppConnection).where(
                    WhatsAppConnection.tenant_id == thread.tenant_id,
                    WhatsAppConnection.connection_id == thread.connection_id,
                )
            )
        ).one()
        thread.sla_alerted_at = now()
        system_event(db, thread, "Reply overdue: the reply target has passed", "sla_breached")
        from janus_api.whatsapp.automation import fire

        await fire(db, thread, "chat_overdue", text=thread.last_message_body or "")
        who = thread.assigned_user_id or account.fallback_user_id
        if who is not None:
            notify(
                claim.tenant_id,
                [who],
                {
                    "title": "Reply overdue",
                    "body": thread.last_message_body or "A customer is waiting",
                    "url": f"/inbox?c={thread.id}",
                    "tag": f"chat-sla-{thread.id}",
                },
            )
    return True
