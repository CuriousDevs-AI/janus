"""Messenger and Instagram Direct as chat channels, beside WhatsApp and email in Chats.

A Page (Messenger) or an Instagram professional account linked to a Page (Instagram API with
Facebook Login) is one channel account in whatsapp_connections: channel = provider = 'messenger'
| 'instagram', waba_id = the Page id (every call uses the Page token), phone_number_id =
'fb:<page id>' | 'ig:<instagram account id>'. The customer has no phone number here, only a
Page-scoped (PSID) or Instagram-scoped id (IGSID), kept on the chat (external_id).

Docs:
- Webhooks: https://developers.facebook.com/docs/messenger-platform/webhooks (object "page") and
  https://developers.facebook.com/docs/instagram-platform/webhooks (object "instagram"); both
  carry entry[].messaging[] with sender, recipient, timestamp and message {mid, text, is_echo}.
- Send API: POST /{page-id}/messages with the Page token, recipient {id}, messaging_type RESPONSE
  inside the 24-hour window; after it, only MESSAGE_TAG with tag HUMAN_AGENT (a person replying,
  up to 7 days, once Meta approves the Human Agent feature).
  https://developers.facebook.com/docs/messenger-platform/send-messages
  https://developers.facebook.com/docs/features-reference/human-agent
- Profile: GET /{PSID}?fields=first_name,last_name and GET /{IGSID}?fields=name,username (needs
  the customer to have written first; an empty answer is normal without Business Asset User
  Profile Access).
"""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError, ProcessingError
from janus_api.core.security import now
from janus_api.plugins.providers import meta_graph
from janus_api.plugins.providers.meta_graph import MetaError, as_dict
from janus_api.sources.models import RawEvent
from janus_api.whatsapp.providers.base import Account, Health, Sent, Upload
from janus_api.whatsapp.schemas import TemplateOut

CHANNELS = ("messenger", "instagram")
STANDARD_HOURS = 24
HUMAN_AGENT_DAYS = 7
NAMES = {"messenger": "Messenger", "instagram": "Instagram"}
# Messenger error subcodes for "outside the window" (Messenger Platform error codes page).
WINDOW_SUBCODES = {2018278, 2534022, 2018065}


def account_key(channel: str, object_id: str) -> str:
    return f"{'fb' if channel == 'messenger' else 'ig'}:{object_id}"


def window(
    channel: str, last_inbound_at: datetime | None
) -> tuple[datetime | None, datetime | None]:
    """(standard window end, Human Agent window end or None) after the customer's last message."""
    if last_inbound_at is None:
        return None, None
    standard = last_inbound_at + timedelta(hours=STANDARD_HOURS)
    extended = (
        last_inbound_at + timedelta(days=HUMAN_AGENT_DAYS)
        if channel in CHANNELS and get_settings().meta_human_agent
        else None
    )
    return standard, extended


def reply_mode(channel: str, last_inbound_at: datetime | None) -> dict[str, str]:
    """How a reply is sent now, or ApiError saying plainly why it cannot be."""
    name = NAMES.get(channel, channel)
    standard, extended = window(channel, last_inbound_at)
    if standard is None:
        raise ApiError(
            "meta_customer_first",
            f"On {name} the customer writes first; then you can reply here.",
            422,
        )
    moment = now()
    if moment < standard:
        return {"messaging_type": "RESPONSE"}
    if extended is not None and moment < extended:
        return {"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"}
    if get_settings().meta_human_agent:
        limit = f"{HUMAN_AGENT_DAYS} days"
    else:
        limit = f"{STANDARD_HOURS} hours"
    raise ApiError(
        "meta_window_closed",
        f"{name} only lets a business reply within {limit} of the customer's last message. "
        "You can reply again as soon as they write.",
        422,
    )


def build_payload(
    channel: str, external_id: str | None, last_inbound_at: datetime | None, kind: str, body: str
) -> dict[str, object]:
    if not external_id:
        raise ApiError(
            "meta_customer_first",
            f"On {NAMES.get(channel, channel)} the customer writes first; then you can reply here.",
            422,
        )
    if kind != "text":
        raise ApiError(
            "provider_unsupported",
            f"Janus sends text replies on {NAMES.get(channel, channel)}; send files from Meta "
            "Business Suite for now.",
            422,
        )
    limit = 1000 if channel == "instagram" else 2000
    if len(body.encode()) > limit:
        raise ApiError(
            "message_too_long",
            f"{NAMES.get(channel, channel)} takes messages up to {limit} bytes; shorten it.",
            422,
        )
    return {
        "to": external_id,
        "type": "text",
        "text": {"body": body},
        **reply_mode(channel, last_inbound_at),
    }


class MetaChat:
    """The send side of a Messenger or Instagram channel (whatsapp/providers contract)."""

    capabilities = frozenset({"session", "inbound"})

    def __init__(self, name: str) -> None:
        self.name = name

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        message: dict[str, object] = {"text": str((payload.get("text") or {}).get("body", ""))}
        data: dict[str, object] = {
            "recipient": {"id": str(payload.get("to", ""))},
            "messaging_type": str(payload.get("messaging_type") or "RESPONSE"),
            "message": message,
        }
        if payload.get("tag"):
            data["tag"] = str(payload["tag"])
        context = payload.get("context")
        if isinstance(context, dict) and isinstance(context.get("message_id"), str):
            data["reply_to"] = {"mid": context["message_id"]}
        try:
            body = await meta_graph.call(
                "POST", f"{account.waba_id}/messages", account.secret, data=data
            )
        except MetaError as error:
            if error.subcode in WINDOW_SUBCODES:
                raise ApiError("meta_window_closed", "The reply window has closed.", 422) from error
            if error.kind == "rate":
                raise ApiError("meta_4", "Meta asked Janus to slow down.", 429) from error
            if error.kind == "transient":
                raise ApiError("meta_unknown_result", error.message, 502) from error
            code = f"meta_{error.meta_code}" if error.meta_code else error.code
            raise ApiError(code, error.message, 422) from error
        mid = body.get("message_id")
        return Sent(mid if isinstance(mid, str) and mid else None, payload)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        raise ApiError("provider_unsupported", "Files are not fetched from this channel.", 422)

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        return []

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        return None

    async def health(self, account: Account) -> Health:
        fields = "name" if self.name == "messenger" else "name,instagram_business_account{username}"
        body = await meta_graph.call(
            "GET", account.waba_id, account.secret, params={"fields": fields}
        )
        name = str(body.get("name") or "")
        ig = body.get("instagram_business_account")
        if self.name == "instagram" and isinstance(ig, dict) and ig.get("username"):
            name = f"@{ig['username']}"
        return Health(status="CONNECTED", display_phone=name[:80], verified_name=name[:200])

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        raise ApiError("not_found", "Messenger and Instagram use Janus's Meta app webhook.", 404)


# ── Incoming (worker) ────────────────────────────────────────────────────────────────────────

ATTACHMENT_WORDS = {
    "image": "📷 Photo",
    "video": "🎥 Video",
    "audio": "🎤 Voice message",
    "file": "📄 File",
    "reel": "🎬 Reel",
    "ig_reel": "🎬 Reel",
    "share": "🔗 Shared post",
    "story_mention": "Mentioned you in a story",
}


def read_message(item: dict[str, Any]) -> tuple[str, str]:
    """(kind, text to show) for a Messenger / Instagram message. Files stay with Meta: the chat
    says what arrived and where to open it."""
    message = as_dict(item.get("message"))
    postback = as_dict(item.get("postback")) if isinstance(item.get("postback"), dict) else None
    if postback is not None:
        return "text", str(postback.get("title") or postback.get("payload") or "")[:2000]
    text = str(message.get("text") or "")[:12000]
    files = message.get("attachments")
    labels = []
    for attachment in files if isinstance(files, list) else []:
        if isinstance(attachment, dict):
            labels.append(ATTACHMENT_WORDS.get(str(attachment.get("type")), "Attachment"))
    if labels:
        note = ", ".join(labels) + " (open it in Meta Business Suite)"
        return "text", f"{text}\n{note}".strip()
    if not text:
        return "text", "[A message Janus cannot show yet; open it in Meta Business Suite]"
    return "text", text


def event_time(item: dict[str, Any]) -> datetime:
    from datetime import UTC

    value = item.get("timestamp")
    if not isinstance(value, int) or value <= 0:
        raise ProcessingError("invalid_whatsapp_timestamp")
    try:
        moment = datetime.fromtimestamp(value / 1000, UTC)
    except (OverflowError, OSError, ValueError) as error:
        raise ProcessingError("invalid_whatsapp_timestamp") from error
    return min(moment, now())


async def profile_name(channel: str, page_token: str, user_id: str) -> str:
    """The customer's name if Meta shares it; '' otherwise (never fails the message)."""
    fields = "first_name,last_name" if channel == "messenger" else "name,username"
    try:
        body = await meta_graph.call("GET", user_id, page_token, params={"fields": fields})
    except ApiError:
        return ""
    if channel == "messenger":
        return " ".join(str(body.get(k) or "") for k in ("first_name", "last_name")).strip()[:160]
    name = str(body.get("name") or "").strip()
    username = str(body.get("username") or "").strip()
    return (name or (f"@{username}" if username else ""))[:160]


async def find_contact(db: AsyncSession, connection_id: int, external_id: str) -> int | None:
    from janus_api.whatsapp.models import Conversation

    found: int | None = await db.scalar(
        select(Conversation.contact_id).where(
            Conversation.connection_id == connection_id, Conversation.external_id == external_id
        )
    )
    return found


async def new_contact(db: AsyncSession, tenant_id: int, name: str, channel: str) -> int:
    """A customer known only by their Messenger / Instagram id (no phone or email yet)."""
    from janus_api.crm.models import Contact

    contact = Contact(
        tenant_id=tenant_id,
        name=name or f"{NAMES.get(channel, channel)} customer",
        phone_e164=None,
        email=None,
        company="",
    )
    db.add(contact)
    await db.flush()
    return contact.id


async def apply_echo(
    db: AsyncSession, event: RawEvent, connection_id: int, item: dict[str, Any]
) -> None:
    """A message the business sent (from the Page inbox, the Instagram app, or Janus itself).
    Janus's own sends are already in the chat; anything else is shown as the team's reply."""
    from janus_api.whatsapp.models import Conversation, Message
    from janus_api.whatsapp.routing import answered

    message = as_dict(item.get("message"))
    mid = str(message.get("mid") or "")[:512]
    if not mid:
        raise ProcessingError("invalid_whatsapp_message")
    if await db.scalar(
        select(Message.id).where(Message.connection_id == connection_id, Message.provider_id == mid)
    ):
        event.result = "duplicate"
        return
    if str(message.get("app_id") or "") == get_settings().meta_app_id:
        event.result = "duplicate"  # Ours; its send result will carry the id.
        return
    recipient = as_dict(item.get("recipient"))
    thread = await db.scalar(
        select(Conversation)
        .where(
            Conversation.connection_id == connection_id,
            Conversation.external_id == str(recipient.get("id") or ""),
        )
        .with_for_update()
    )
    if thread is None:
        event.result = "ignored"
        return
    sent_at = event_time(item)
    kind, body = read_message(item)
    db.add(
        Message(
            tenant_id=event.tenant_id,
            connection_id=connection_id,
            conversation_id=thread.id,
            direction="outbound",
            kind=kind,
            body=body,
            payload=item,
            provider_id=mid,
            status="sent",
            source="phone",
            created_at=sent_at,
        )
    )
    thread.last_message_at = max(thread.last_message_at, sent_at)
    thread.last_message_body = body[:200]
    answered(thread, sent_at)
    event.contact_id, event.result = thread.contact_id, "echo"


async def apply_watermark(
    db: AsyncSession, event: RawEvent, connection_id: int, item: dict[str, Any]
) -> None:
    """Messenger delivery / read receipts: every message sent before the watermark is delivered
    (or read). Instagram sends `read` with a mid."""
    from janus_api.whatsapp.models import Conversation, Message

    receipt = as_dict(item.get("read") or item.get("delivery"))
    status = "read" if isinstance(item.get("read"), dict) else "delivered"
    event.result = "delivery_update"
    if not isinstance(receipt, dict):
        return
    sender = as_dict(item.get("sender"))
    thread_id = await db.scalar(
        select(Conversation.id).where(
            Conversation.connection_id == connection_id,
            Conversation.external_id == str(sender.get("id") or ""),
        )
    )
    if thread_id is None:
        return
    allowed = ("accepted", "sent") if status == "delivered" else ("accepted", "sent", "delivered")
    query = update(Message).where(
        Message.conversation_id == thread_id,
        Message.direction == "outbound",
        Message.status.in_(allowed),
    )
    mids = receipt.get("mids")
    watermark = receipt.get("watermark")
    if isinstance(watermark, int) and watermark > 0:
        from datetime import UTC

        query = query.where(Message.created_at <= datetime.fromtimestamp(watermark / 1000, UTC))
    elif isinstance(receipt.get("mid"), str):
        query = query.where(Message.provider_id == receipt["mid"])
    elif isinstance(mids, list) and mids:
        query = query.where(Message.provider_id.in_([str(m) for m in mids][:100]))
    else:
        return
    await db.execute(query.values(status=status, status_at=now()))
