"""Sending a quote from Janus: by the company's email inbox (PDF attached) or WhatsApp number
(the PDF as a document inside the 24-hour window, or an approved template with the link as a
body value outside it), or recorded as sent outside Janus.

Messages are written to whatsapp_messages here, the way whatsapp/automation.py::_send does it
(do-not-contact, STOP, opt-in for templates, the 24-hour window, a deterministic client_key), so
they land in the customer's chat thread and the existing send worker delivers them. Delivered and
read show from the message's own status.
"""

import asyncio
import base64
import hashlib
import hmac
import re
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core import gst
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now, random_token
from janus_api.crm import deals, quotes, quotes_doc
from janus_api.crm import quote_schemas as qs
from janus_api.crm.models import Contact, Deal, Lead
from janus_api.crm.quote_models import CrmQuote, CrmQuoteEvent, CrmQuoteVersion
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp import providers, routing
from janus_api.whatsapp.models import ChatMedia, Conversation, Message, WhatsAppConnection


def link_token(quote: CrmQuote) -> str:
    """The customer's link: derived from the server's secret, so only its sha256 is stored and a
    stolen database cannot open quotes; the same link can still be shown again to the team."""
    secret = get_settings().jwt_secret.get_secret_value().encode()
    message = f"quote-link:{quote.tenant_id}:{quote.id}:{quote.created_at.isoformat()}".encode()
    return (
        base64.urlsafe_b64encode(hmac.new(secret, message, hashlib.sha256).digest())
        .decode()
        .rstrip("=")
    )


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def link_url(token: str) -> str:
    return f"{get_settings().frontend_url.rstrip('/')}/q/{token}"


async def ensure_link(db: AsyncSession, quote: CrmQuote) -> str:
    if quote.created_at is None:
        await db.refresh(quote, ["created_at"])
    token = link_token(quote)
    quote.public_token_hash = token_hash(token)
    return link_url(token)


def current_link(quote: CrmQuote) -> str | None:
    if not quote.public_token_hash or quote.created_at is None:
        return None
    token = link_token(quote)
    return link_url(token) if token_hash(token) == quote.public_token_hash else None


def _display(day: Any) -> str:
    return day.strftime("%-d %b %Y") if day else ""


async def _texts(
    db: AsyncSession, quote: CrmQuote, contact: Contact, link: str
) -> tuple[str, str, str]:
    """Subject, email body and WhatsApp text, ready to edit."""
    from janus_api.org import overview as org

    company = await org.company(db, quote.tenant_id)
    sender = (
        await db.scalar(select(User.name).where(User.id == quote.owner_id))
        if quote.owner_id
        else None
    )
    total = quotes_doc.inr(quote.total_paise)
    valid = f", valid until {_display(quote.valid_until)}" if quote.valid_until else ""
    about = f" for {quote.title}" if quote.title else ""
    name = (contact.name or "").split(" ")[0] or "there"
    company_name = company.name if company else ""
    subject = f"Quotation {quote.number}{about}"[:300]
    body = (
        f"Dear {name},\n\nPlease find attached our quotation {quote.number}{about}: ₹{total}"
        f" including GST{valid}.\n\nYou can view, download and accept it here: {link}\n\n"
        f"Regards,\n{sender or ''}\n{company_name}".strip()
    )
    whatsapp = (
        f"Hello {name}, here is our quotation {quote.number}{about}: ₹{total} including GST{valid}."
        f" View and accept it here: {link}"
    )
    return subject, body, whatsapp


async def _contact(db: AsyncSession, quote: CrmQuote) -> tuple[Contact, Lead]:
    row = (
        await db.execute(
            select(Contact, Lead)
            .join(Lead, (Lead.contact_id == Contact.id) & (Lead.tenant_id == Contact.tenant_id))
            .join(
                Deal,
                (Deal.lead_id == Lead.id) & (Deal.tenant_id == Lead.tenant_id),
            )
            .where(Deal.id == quote.deal_id, Deal.tenant_id == quote.tenant_id)
        )
    ).first()
    if row is None:
        raise ApiError("not_found", "The quote's customer was not found.", 404)
    return row[0], row[1]


async def _numbers(db: AsyncSession) -> list[tuple[WhatsAppConnection, str]]:
    rows = (
        await db.execute(
            select(WhatsAppConnection, SourceConnection.status)
            .join(SourceConnection, SourceConnection.id == WhatsAppConnection.connection_id)
            .order_by(WhatsAppConnection.is_default.desc(), WhatsAppConnection.id)
        )
    ).all()
    return [(r[0], r[1]) for r in rows]


def _ready(number: WhatsAppConnection, status: str) -> bool:
    return status == "connected" and number.webhook_verified_at is not None


async def _thread(
    db: AsyncSession, tenant_id: int, number: WhatsAppConnection, contact: Contact
) -> Conversation | None:
    thread: Conversation | None = await db.scalar(
        select(Conversation).where(
            Conversation.tenant_id == tenant_id,
            Conversation.connection_id == number.connection_id,
            Conversation.contact_id == contact.id,
        )
    )
    return thread


def _window_open(thread: Conversation | None) -> bool:
    return bool(
        thread is not None
        and thread.last_inbound_at is not None
        and thread.last_inbound_at + timedelta(hours=24) > now()
    )


async def _templates(number: WhatsAppConnection) -> tuple[list[dict[str, Any]], str | None]:
    if "templates" not in providers.capabilities(number.provider):
        return [], "This number's provider cannot send templates."
    try:
        found = await asyncio.wait_for(
            providers.get(number.provider).templates(providers.account_for(number)), timeout=6
        )
    except (ApiError, TimeoutError, OSError) as error:
        return [], getattr(error, "message", None) or "Templates could not be loaded."
    return [
        {
            "name": t.name,
            "language": t.language,
            "body": t.body,
            "parameterCount": t.parameterCount,
        }
        for t in found
    ], None


async def send_options(db: AsyncSession, actor: Actor, quote_id: int) -> qs.SendOptions:
    quote = await quotes.visible(db, actor, quote_id)
    contact, _lead = await _contact(db, quote)
    link = current_link(quote) or link_url(link_token(quote))
    subject, body, whatsapp = await _texts(db, quote, contact, link)
    channels: list[qs.SendChannel] = []
    for number, status in await _numbers(db):
        ready = _ready(number, status)
        thread = await _thread(db, quote.tenant_id, number, contact)
        window = number.channel == "whatsapp" and _window_open(thread)
        templates: list[dict[str, Any]] = []
        problem = None if ready else "Not connected. Finish it in Customer chats → Numbers."
        if number.channel == "whatsapp" and ready and not window:
            templates, problem = await _templates(number)
        channels.append(
            qs.SendChannel(
                numberId=str(number.connection_id),
                channel=number.channel,
                label=number.label
                or number.verified_name
                or number.display_phone
                or number.channel,
                ready=ready,
                windowOpen=window,
                templates=templates,
                problem=problem,
            )
        )
    rows = await quotes.lines_of(db, quote)
    seller = await quotes.seller_info(db, quote.tenant_id)
    stage = (await deals.get(db, actor, quote.deal_id))[0].stage
    return qs.SendOptions(
        contactName=contact.name or "",
        email=contact.email,
        phone=contact.phone_e164,
        whatsappOptIn=contact.whatsapp_opt_in,
        doNotContact=contact.do_not_contact,
        channels=channels,
        filename=quotes.filename(quote),
        link=current_link(quote),
        subject=subject,
        message=body,
        whatsappText=whatsapp,
        blockers=quotes.blockers(quote, rows, bool(seller.gstin), stage),
    )


async def _pdf_media(
    db: AsyncSession,
    quote: CrmQuote,
    thread: Conversation,
    version: CrmQuoteVersion,
    name: str,
    user_id: int | None,
) -> ChatMedia:
    data, key = await quotes_doc.stored_pdf(quote, version)
    media = ChatMedia(
        tenant_id=thread.tenant_id,
        conversation_id=thread.id,
        direction="outbound",
        mime_type="application/pdf",
        filename=name,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        storage_key=key,
        status="stored",
        uploaded_by=user_id,
    )
    db.add(media)
    await db.flush()
    return media


async def queue(
    db: AsyncSession,
    quote: CrmQuote,
    *,
    channel: str,
    number: WhatsAppConnection,
    contact: Contact,
    lead: Lead,
    sender_id: int,
    text: str,
    subject: str = "",
    version: CrmQuoteVersion | None = None,
    template: tuple[str, str, list[str]] | None = None,
    key: str,
    note: str,
) -> Message:
    """Writes one outbound message for this quote into the customer's chat thread."""
    from janus_api.whatsapp.service import get_or_create_conversation

    thread = await get_or_create_conversation(db, quote.tenant_id, number.connection_id, contact.id)
    if thread.lead_id is None:
        thread.lead_id, thread.crm_id = lead.id, lead.crm_id
    existing = await db.scalar(
        select(Message).where(Message.conversation_id == thread.id, Message.client_key == key)
    )
    if existing is not None:
        return existing
    if contact.do_not_contact:
        raise ApiError("do_not_contact", "This customer asked not to be contacted.", 409)
    callback = random_token()
    marks = {"quote_id": str(quote.id), "quote_number": quote.number}
    media: ChatMedia | None = None
    filename = quotes.filename(quote, version.version if version else None)
    if channel == "email":
        if not contact.email:
            raise ApiError("email_required", "The customer has no email address.", 422)
        domain = (number.provider_config.get("from_address", "").rsplit("@", 1) + ["janus.local"])[
            1
        ]
        kind = "email"
        payload: dict[str, Any] = {
            "type": "email",
            "to": contact.email,
            "subject": (subject or f"Quotation {quote.number}")[:500],
            "text": text,
            "message_id": f"<janus.{random_token()[:24]}@{domain}>",
            **marks,
        }
        if version is not None:
            media = await _pdf_media(db, quote, thread, version, filename, sender_id)
        body = text
    else:
        if not contact.phone_e164:
            raise ApiError("phone_required", "The customer has no phone number.", 422)
        if thread.opted_out_at is not None:
            raise ApiError(
                "opted_out",
                "This customer sent STOP. They can be messaged after they write START.",
                409,
            )
        to = contact.phone_e164.lstrip("+")
        if template is not None:
            if "templates" not in providers.capabilities(number.provider):
                raise ApiError("provider_unsupported", "This number cannot send templates.", 422)
            if not contact.whatsapp_opt_in:
                raise ApiError(
                    "whatsapp_opt_in_required",
                    "No WhatsApp opt-in is recorded for this customer: only a reply inside 24 hours"
                    " of their message can be sent.",
                    409,
                )
            name, language, params = template
            options = await providers.get(number.provider).templates(
                providers.account_for(number), name=name
            )
            found = next(
                (t for t in options if t.name == name and (not language or t.language == language)),
                None,
            )
            if found is None or found.parameterCount != len(params):
                raise ApiError(
                    "template_unavailable",
                    "Choose an approved template and fill every value.",
                    422,
                )
            rendered = re.sub(r"\{\{(\d+)\}\}", lambda m: params[int(m[1]) - 1], found.body)
            body = "\n".join(filter(None, [found.header, rendered, found.footer]))
            kind = "template"
            payload = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": to,
                "type": "template",
                "template": {
                    "name": found.name,
                    "language": {"code": found.language},
                    **(
                        {
                            "components": [
                                {
                                    "type": "body",
                                    "parameters": [{"type": "text", "text": p} for p in params],
                                }
                            ]
                        }
                        if params
                        else {}
                    ),
                },
                **marks,
            }
        else:
            if not _window_open(thread):
                raise ApiError(
                    "template_required",
                    "The 24-hour reply window is closed: choose an approved template.",
                    422,
                )
            body = text
            if version is not None and "media" in providers.capabilities(number.provider):
                media = await _pdf_media(db, quote, thread, version, filename, sender_id)
                kind = "document"
                payload = {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": to,
                    "type": "document",
                    "document": {"id": None, "caption": text[:1024], "filename": filename},
                    **marks,
                }
            else:
                kind = "text"
                payload = {
                    "messaging_product": "whatsapp",
                    "recipient_type": "individual",
                    "to": to,
                    "type": "text",
                    "text": {"body": text, "preview_url": True},
                    **marks,
                }
    if not body.strip():
        raise ApiError("message_required", "Write the message.", 422)
    payload["biz_opaque_callback_data"] = callback
    message = Message(
        tenant_id=quote.tenant_id,
        connection_id=thread.connection_id,
        conversation_id=thread.id,
        direction="outbound",
        kind=kind,
        body=body[:12000],
        payload=payload,
        callback_token=callback,
        client_key=key,
        sender_id=sender_id,
        status="queued",
        media_id=media.id if media else None,
        subject=str(payload.get("subject") or "")[:500] or None,
    )
    db.add(message)
    thread.last_message_at = now()
    thread.last_message_body = (body or str(payload.get("subject") or ""))[:200]
    routing.system_event(db, thread, note, "quote", sender_id)
    await db.flush()
    return message


async def send(
    db: AsyncSession, actor: Actor, quote_id: int, data: qs.SendIn, ip: str | None
) -> qs.SendOut:
    quote = await quotes.visible(db, actor, quote_id, lock=True)
    if quote.status not in quotes.OPEN:
        raise ApiError("invalid_quote_status", f"A {quote.status} quote cannot be sent.", 409)
    deal = (await deals.get(db, actor, quote.deal_id, lock=True))[0]
    if deal.stage in ("won", "lost"):
        raise ApiError("deal_closed", "This deal is closed. Reopen it to send its quote.", 409)
    await quotes.check_can_close(db, quote, accepting=True)
    if data.channel != "manual" and not actor.user.email_verified_at:
        raise ApiError("email_unverified", "Verify your email before sending messages.", 403)
    contact, lead = await _contact(db, quote)
    version = await quotes_doc.freeze(db, quote, actor.user.id)
    link = await ensure_link(db, quote)
    message: Message | None = None
    whatsapp_url = None
    channel_label = {"email": "by email", "whatsapp": "on WhatsApp", "manual": "outside Janus"}
    if data.channel == "manual":
        if contact.phone_e164:
            _s, _b, text = await _texts(db, quote, contact, link)
            from urllib.parse import quote as urlquote

            whatsapp_url = f"https://wa.me/{contact.phone_e164.lstrip('+')}?text={urlquote(text)}"
    else:
        if not data.numberId or not data.numberId.isdigit():
            raise ApiError("number_required", "Choose the inbox or number to send from.", 422)
        number = await db.scalar(
            select(WhatsAppConnection).where(WhatsAppConnection.connection_id == int(data.numberId))
        )
        if number is None:
            raise ApiError("not_found", "That inbox or number was not found.", 404)
        status = await db.scalar(
            select(SourceConnection.status).where(SourceConnection.id == number.connection_id)
        )
        if not _ready(number, status or ""):
            raise ApiError("whatsapp_not_ready", "That inbox or number is not connected.", 409)
        expected = "email" if data.channel == "email" else "whatsapp"
        if number.channel != expected:
            raise ApiError(
                "wrong_channel",
                f"Choose a {expected} {'inbox' if expected == 'email' else 'number'}.",
                422,
            )
        subject, body, wa_text = await _texts(db, quote, contact, link)
        text = data.message.strip() or (body if data.channel == "email" else wa_text)
        if (
            link not in text
            and data.channel != "whatsapp"
            or (data.channel == "whatsapp" and not data.templateName and link not in text)
        ):
            text = f"{text}\n\n{link}"
        sends = await db.scalar(
            select(func.count(CrmQuoteEvent.id)).where(
                CrmQuoteEvent.tenant_id == quote.tenant_id,
                CrmQuoteEvent.quote_id == quote.id,
                CrmQuoteEvent.kind == "sent",
            )
        )
        template = (
            (data.templateName, data.language or "", [p.strip() for p in data.parameters])
            if data.channel == "whatsapp" and data.templateName
            else None
        )
        message = await queue(
            db,
            quote,
            channel=data.channel,
            number=number,
            contact=contact,
            lead=lead,
            sender_id=actor.user.id,
            text=text,
            subject=data.subject.strip() or subject,
            version=version,
            template=template,
            key=f"quote:{quote.id}:v{quote.version or 1}:{data.channel}:{(sends or 0) + 1}",
            note=f"Quote {quote.number} sent {channel_label[data.channel]} by {actor.user.name}",
        )
    first = quote.status == "draft"
    ts = now()
    quote.status = "sent"
    quote.sent_at = quote.sent_at if not first and quote.sent_at else ts
    quote.sent_channel = data.channel
    if message is not None:
        quote.sent_conversation_id = message.conversation_id
    quote.updated_at = ts
    await db.flush()
    quotes.event(
        db,
        quote,
        "sent",
        user_id=actor.user.id,
        channel=data.channel,
        message_id=message.id if message else None,
        ip=ip,
        details={
            "sha256": version.sha256,
            "to": (contact.email if data.channel == "email" else contact.phone_e164) or "",
            "note": data.note.strip(),
        },
    )
    quotes._audit(
        db, quote, "quote.status_changed", actor.user.id, status="sent", channel=data.channel
    )
    if first:
        await quotes.enqueue(db, quote, "quote_sent")
    return qs.SendOut(
        quote=await quotes.one(db, quote, actor),
        link=link,
        messageId=str(message.id) if message else None,
        conversationId=str(message.conversation_id) if message else None,
        whatsappUrl=whatsapp_url,
    )


async def remind(db: AsyncSession, quote: CrmQuote) -> str:
    """One reminder before expiry, by the channel the quote went out on. Email always (unless
    the customer asked not to be contacted); WhatsApp only inside the 24-hour window. Returns what
    happened, for the event log."""
    if not quote.sent_conversation_id or quote.owner_id is None:
        return "skipped: not sent from Janus"
    thread = await db.get(Conversation, quote.sent_conversation_id)
    if thread is None:
        return "skipped: chat not found"
    number = await db.scalar(
        select(WhatsAppConnection).where(WhatsAppConnection.connection_id == thread.connection_id)
    )
    contact = await db.get(Contact, thread.contact_id)
    if number is None or contact is None:
        return "skipped: inbox not found"
    if contact.do_not_contact:
        return "skipped: the customer asked not to be contacted"
    if number.channel == "whatsapp" and not _window_open(thread):
        return "skipped: the WhatsApp window is closed"
    lead = await db.get(Lead, thread.lead_id) if thread.lead_id else None
    if lead is None:
        contact_lead = await _contact(db, quote)
        lead = contact_lead[1]
    link = current_link(quote)
    if link is None:
        return "skipped: no link"
    days = (quote.valid_until - quotes.today()).days if quote.valid_until else 0
    when = "today" if days <= 0 else "tomorrow" if days == 1 else f"in {days} days"
    name = (contact.name or "").split(" ")[0] or "there"
    total = quotes_doc.inr(quote.total_paise)
    text = (
        f"Hello {name}, a reminder that our quotation {quote.number} (₹{total}) is valid until"
        f" {_display(quote.valid_until)}, {when}. You can view and accept it here: {link}"
    )
    try:
        await queue(
            db,
            quote,
            channel=number.channel,
            number=number,
            contact=contact,
            lead=lead,
            sender_id=quote.owner_id,
            text=text,
            subject=f"Reminder: quotation {quote.number}",
            key=f"quote:{quote.id}:v{quote.version or 1}:reminder:{(quote.reminders_sent or 0) + 1}",  # noqa: E501
            note=f"Reminder for quote {quote.number} sent automatically",
        )
    except ApiError as error:
        return f"skipped: {error.message}"
    return "sent"


__all__ = ["send", "send_options", "remind", "link_token", "token_hash", "current_link", "gst"]
