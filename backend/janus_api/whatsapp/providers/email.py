"""Email as a chat channel: mail in through a forwarding webhook, mail out through the mailbox's
own SMTP server (so SPF, DKIM and DMARC are the business's, and replies land in their Sent box
habits). Gmail and Microsoft 365 sign-in can come later behind the same interface.

Inbound: any service that POSTs the message to the mailbox's secret address, either as raw
MIME (Cloudflare Email Routing worker, SES relay, a small forwarder) or as Postmark's inbound JSON.

Threading: our own Message-ID on every reply, In-Reply-To and References to the customer's last
mail; inbound mail finds its chat by the sender (one chat per customer per mailbox, like a
WhatsApp number), and its quoted message by In-Reply-To.
"""

import asyncio
import base64
import ipaddress
import json
import re
import smtplib
import socket
import ssl
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, getaddresses, parseaddr, parsedate_to_datetime
from html import unescape
from typing import Any

from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.whatsapp.providers.base import Account, Health, Sent, Upload
from janus_api.whatsapp.schemas import TemplateOut

SMTP_PORTS = {25, 465, 587, 2525}
MAX_TEXT = 12000


@dataclass
class Attachment:
    filename: str
    mime: str
    data: bytes


@dataclass
class ParsedEmail:
    message_id: str
    sender: str
    name: str
    subject: str
    text: str
    sent_at: str
    in_reply_to: str = ""
    references: str = ""
    automatic: bool = False
    recipients: list[str] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)


def html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", "", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", html)
    return unescape(re.sub(r"<[^>]+>", "", html))


QUOTE_MARKERS = (
    re.compile(r"^On .{4,200}wrote:\s*$", re.M),  # Gmail, Apple Mail
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}", re.M | re.I),  # Outlook
    re.compile(r"^From:\s.+\n(Sent|Date):\s", re.M),  # Outlook web
    re.compile(r"^-{2,}\s*Forwarded message\s*-{2,}", re.M | re.I),
)


def strip_quoted(text: str) -> str:
    """The new part of a reply: everything above the quoted earlier mail."""
    cut = len(text)
    for marker in QUOTE_MARKERS:
        found = marker.search(text)
        if found:
            cut = min(cut, found.start())
    lines = text[:cut].rstrip().split("\n")
    while lines and lines[-1].lstrip().startswith(">"):
        lines.pop()
    return "\n".join(lines).strip() or text.strip()


def _when(value: str | None) -> str:
    try:
        moment = parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        moment = None
    return str(int((moment or now()).timestamp()))


def _automatic(get: Any) -> bool:
    """Out-of-office, bounces and lists: shown, but never answered automatically or looped."""
    auto = str(get("Auto-Submitted") or "no").lower()
    precedence = str(get("Precedence") or "").lower()
    return auto != "no" or precedence in ("bulk", "auto_reply", "list", "junk")


def parse_mime(raw: bytes) -> ParsedEmail:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    name, sender = parseaddr(str(message.get("From", "")))
    plain = message.get_body(preferencelist=("plain",))
    html = message.get_body(preferencelist=("html",))
    text = ""
    if plain is not None:
        text = str(plain.get_content())
    elif html is not None:
        text = html_to_text(str(html.get_content()))
    attachments = []
    for part in message.iter_attachments():
        data = part.get_payload(decode=True)
        if isinstance(data, bytes) and data:
            attachments.append(
                Attachment(
                    filename=str(part.get_filename() or "attachment")[:255],
                    mime=part.get_content_type(),
                    data=data,
                )
            )
    return ParsedEmail(
        message_id=str(message.get("Message-ID", "")).strip()[:500],
        sender=sender.lower(),
        name=name[:160],
        subject=str(message.get("Subject", "")).strip()[:500],
        text=strip_quoted(text)[:MAX_TEXT],
        sent_at=_when(message.get("Date")),
        in_reply_to=str(message.get("In-Reply-To", "")).strip()[:500],
        references=str(message.get("References", "")).strip()[:4000],
        automatic=_automatic(message.get),
        recipients=[
            a.lower()
            for _, a in getaddresses(message.get_all("To", []) + message.get_all("Cc", []))
        ],
        attachments=attachments,
    )


def parse_postmark(data: dict[str, Any]) -> ParsedEmail:
    headers = {
        str(h.get("Name", "")).lower(): str(h.get("Value", ""))
        for h in data.get("Headers", [])
        if isinstance(h, dict)
    }
    full = data.get("FromFull", {}) if isinstance(data.get("FromFull"), dict) else {}
    sender = str(full.get("Email") or parseaddr(str(data.get("From", "")))[1]).lower()
    text = str(data.get("StrippedTextReply") or data.get("TextBody") or "")
    if not text and data.get("HtmlBody"):
        text = html_to_text(str(data["HtmlBody"]))
    attachments = []
    for item in data.get("Attachments", []) if isinstance(data.get("Attachments"), list) else []:
        try:
            content = base64.b64decode(str(item.get("Content", "")), validate=True)
        except ValueError:
            continue
        if content:
            attachments.append(
                Attachment(
                    filename=str(item.get("Name") or "attachment")[:255],
                    mime=str(item.get("ContentType") or "application/octet-stream"),
                    data=content,
                )
            )
    recipients = [
        str(r.get("Email", "")).lower()
        for key in ("ToFull", "CcFull")
        for r in (data.get(key) or [])
        if isinstance(r, dict)
    ]
    return ParsedEmail(
        message_id=(headers.get("message-id") or f"<{data.get('MessageID', '')}@postmark>")[:500],
        sender=sender,
        name=str(full.get("Name", ""))[:160],
        subject=str(data.get("Subject", "")).strip()[:500],
        text=strip_quoted(text)[:MAX_TEXT],
        sent_at=_when(str(data.get("Date") or "")),
        in_reply_to=headers.get("in-reply-to", "")[:500],
        references=headers.get("references", "")[:4000],
        automatic=_automatic(lambda key: headers.get(key.lower())),
        recipients=recipients,
        attachments=attachments,
    )


def parse(body: bytes, content_type: str) -> ParsedEmail:
    if "json" in content_type:
        try:
            data = json.loads(body)
        except ValueError as error:
            raise ApiError(
                "invalid_payload", "The email webhook is not valid JSON.", 422
            ) from error
        if not isinstance(data, dict):
            raise ApiError("invalid_payload", "The email webhook is not an object.", 422)
        parsed = parse_postmark(data)
    else:
        parsed = parse_mime(body)
    if "@" not in parsed.sender:
        raise ApiError("invalid_payload", "The email has no sender address.", 422)
    if not parsed.message_id:
        raise ApiError("invalid_payload", "The email has no Message-ID.", 422)
    return parsed


def public_host(host: str, port: int) -> None:
    """Refuses SMTP servers on private, loopback or link-local addresses (no reaching into the
    network Janus runs in) and unusual ports."""
    if port not in SMTP_PORTS:
        raise ApiError("smtp_port_invalid", "Use SMTP port 465, 587, 25 or 2525.", 422)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise ApiError("smtp_host_invalid", "That SMTP server name was not found.", 422) from error
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ApiError(
                "smtp_host_invalid", "Use your email provider's public SMTP server.", 422
            )


def _smtp(account: Account) -> smtplib.SMTP:
    host = account.config.get("smtp_host", "")
    port = int(account.config.get("smtp_port", "587") or 587)
    public_host(host, port)
    context = ssl.create_default_context()
    if account.config.get("smtp_security") == "ssl" or port == 465:
        client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=20, context=context)
    else:
        client = smtplib.SMTP(host, port, timeout=20)
        client.starttls(context=context)
    user = account.config.get("smtp_username", "")
    if user:
        client.login(user, account.secret)
    return client


def build(account: Account, payload: dict[str, Any], media: Upload | None) -> EmailMessage:
    message = EmailMessage()
    message["From"] = formataddr(
        (account.config.get("from_name", ""), account.config.get("from_address", ""))
    )
    message["To"] = str(payload["to"])
    message["Subject"] = str(payload.get("subject") or "")
    message["Message-ID"] = str(payload["message_id"])
    if payload.get("in_reply_to"):
        message["In-Reply-To"] = str(payload["in_reply_to"])
        message["References"] = str(payload.get("references") or payload["in_reply_to"])
    # Only the RFC 8058 unsubscribe pair may be added, never a value that could start a new line.
    given = payload.get("headers")
    extra: dict[str, Any] = given if isinstance(given, dict) else {}
    one_click = extra.get("List-Unsubscribe-Post") == "List-Unsubscribe=One-Click"
    for name in ("List-Unsubscribe", "List-Unsubscribe-Post"):
        value = extra.get(name)
        if isinstance(value, str) and value and "\r" not in value and "\n" not in value:
            if name == "List-Unsubscribe-Post" and not one_click:
                continue
            message[name] = value
    message.set_content(str(payload.get("text") or ""))
    # A tracked email (crm/email_tracking.py) also carries an HTML version of the same text.
    if isinstance(payload.get("html"), str) and payload["html"]:
        message.add_alternative(payload["html"], subtype="html")
    if media is not None:
        maintype, _, subtype = (media.mime or "application/octet-stream").partition("/")
        message.add_attachment(
            media.data,
            maintype=maintype,
            subtype=subtype or "octet-stream",
            filename=media.filename or "attachment",
        )
    return message


class EmailSmtp:
    name = "email"
    capabilities = frozenset({"session", "media", "inbound"})

    async def send(self, account: Account, payload: dict[str, Any], media: Upload | None) -> Sent:
        message = build(account, payload, media)

        def deliver() -> None:
            try:
                client = _smtp(account)
            except smtplib.SMTPAuthenticationError as error:
                raise ApiError(
                    "provider_auth_failed", "The mail server refused the login.", 422
                ) from error
            except (OSError, smtplib.SMTPException) as error:
                # Nothing was handed over yet: a plain failure the agent may retry.
                raise ApiError(
                    "email_server_unreachable", "The mail server could not be reached.", 422
                ) from error
            try:
                client.send_message(message)
            except smtplib.SMTPRecipientsRefused as error:
                raise ApiError(
                    "email_recipient_refused", "The mail server refused the address.", 422
                ) from error
            except smtplib.SMTPServerDisconnected as error:
                raise ApiError(
                    "provider_unknown_result", "The mail server hung up mid-send.", 502
                ) from error
            finally:
                try:
                    client.quit()
                except (OSError, smtplib.SMTPException):
                    pass

        await asyncio.to_thread(deliver)
        return Sent(str(payload["message_id"]), payload)

    async def download_media(
        self, account: Account, media_ref: str
    ) -> tuple[bytes, str, str | None]:
        raise ApiError(
            "media_download_failed", "Email attachments are saved when they arrive.", 422
        )

    async def templates(self, account: Account, name: str | None = None) -> list[TemplateOut]:
        return []

    async def mark_read(self, account: Account, message_id: str, typing: bool) -> None:
        return None

    async def health(self, account: Account) -> Health:
        def check() -> None:
            try:
                client = _smtp(account)
            except smtplib.SMTPAuthenticationError as error:
                raise ApiError(
                    "provider_auth_failed", "The mail server refused the login.", 422
                ) from error
            except (OSError, smtplib.SMTPException) as error:
                raise ApiError(
                    "email_server_unreachable", "The mail server could not be reached.", 422
                ) from error
            try:
                client.quit()
            except (OSError, smtplib.SMTPException):
                pass

        await asyncio.to_thread(check)
        return Health(
            display_phone=account.config.get("from_address", ""),
            verified_name=account.config.get("from_name", ""),
        )

    def inbound(
        self, account: Account, body: bytes, headers: dict[str, str]
    ) -> list[tuple[str, dict[str, Any]]]:
        raise ApiError("invalid_payload", "Email arrives through the email intake.", 422)
