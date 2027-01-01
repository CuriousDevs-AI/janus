"""What a sequence step says, and putting it in the chat outbox.

Sends follow whatsapp/automation.py::_send: a row in whatsapp_messages for the company's number or
mailbox, which the existing send worker delivers. The checks are the same (do not contact, STOP,
WhatsApp opt-in for templates, the 24-hour window for free text, the provider's capabilities and
the live template's parameter count). The client key is `seq:{enrollment}:{step}`, so one step
never puts two messages in the outbox, even if it runs again.
"""

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.models import User
from janus_api.channels.models import TemplateParameter
from janus_api.channels.variables import VARIABLE_BY_KEY, VARIABLE_CATALOGUE
from janus_api.core.errors import ApiError
from janus_api.core.money import inr_exact, rupees_to_paise
from janus_api.core.security import now, random_token
from janus_api.crm import field_security
from janus_api.crm.models import Contact, Deal, Lead
from janus_api.crm.template_models import MessageTemplate
from janus_api.org.models import Tenant
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp import identity, providers, routing
from janus_api.whatsapp.models import Conversation, Message, WhatsAppConnection

POSITIONAL = re.compile(r"\{\{\s*(\d+)\s*\}\}")
NAMED = re.compile(r"\{\{\s*([a-z_]+\.[a-z_]+)\s*\}\}")
UNSUBSCRIBE = re.compile(r"\{\{\s*unsubscribe_url\s*\}\}")

# What happens to the enrolment when a step cannot go out.
Action = Literal["pause", "skip", "retry"]


class StepError(Exception):
    def __init__(self, code: str, message: str, action: Action = "pause") -> None:
        super().__init__(message)
        self.code, self.message, self.action = code, message, action


@dataclass
class Rendered:
    mode: Literal["template", "text", "email"]
    subject: str = ""
    body: str = ""
    parameters: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def sample_context() -> dict[str, str]:
    return {v["key"]: v["sample"] for v in VARIABLE_CATALOGUE}


# Values that belong to a field a role can hide.
HIDDEN_VALUES = {
    "contact.email": "email",
    "contact.phone": "phone",
    "deal.value": "amount",
    "owner.name": "owner",
    "owner.email": "owner",
    "owner.phone": "owner",
}


async def context(
    db: AsyncSession, tenant_id: int, lead: Lead | None, contact: Contact, owner_id: int | None
) -> dict[str, str]:
    """The values {{contact.first_name}}, {{lead.stage}}, {{owner.name}} … stand for."""
    parts = (contact.name or "").split()
    values = {
        "contact.first_name": parts[0] if parts else "",
        "contact.last_name": " ".join(parts[1:]),
        "contact.full_name": contact.name or "",
        "contact.email": contact.email or "",
        "contact.phone": contact.phone_e164 or "",
        "contact.company": contact.company or "",
        "company.name": await db.scalar(select(Tenant.name).where(Tenant.id == tenant_id)) or "",
        "company.address": "",
    }
    if lead is not None:
        values["lead.stage"] = lead.stage.replace("_", " ").title()
        values["lead.source"] = lead.source.replace("_", " ").title()
        deal = await db.scalar(
            select(Deal).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead.id)
        )
        if deal is not None:
            values["deal.name"] = deal.name
            values["deal.value"] = inr_exact(rupees_to_paise(deal.amount))
            values["deal.stage"] = deal.stage.replace("_", " ").title()
            values["deal.expected_close"] = (
                deal.expected_close_at.strftime("%-d %b %Y") if deal.expected_close_at else ""
            )
    if owner_id is not None:
        owner = (
            await db.execute(select(User.name, User.email, User.phone).where(User.id == owner_id))
        ).first()
        if owner is not None:
            values["owner.name"] = owner.name or ""
            values["owner.email"] = owner.email or ""
            values["owner.phone"] = owner.phone or ""
    # A preview shows no field hidden from the person asking; a message sent by the worker
    # (no one asking) carries the real values.
    return hide(values, field_security.current().hidden)


def hide(values: dict[str, str], hidden: frozenset[str]) -> dict[str, str]:
    """`values` with those of a hidden field read as hidden ("(owner hidden)")."""
    return {
        key: field_security.HIDDEN_WORDS[field_key]
        if value and (field_key := HIDDEN_VALUES.get(key)) in hidden
        else value
        for key, value in values.items()
    }


def fill(text: str, values: dict[str, str], missing: list[str]) -> str:
    """Replaces {{group.field}} with its value; unknown or empty ones are noted as missing."""

    def sub(match: re.Match[str]) -> str:
        key = match[1]
        value = values.get(key, "")
        if not value:
            missing.append(key)
        return value

    return NAMED.sub(sub, text)


def template_body(template: MessageTemplate) -> tuple[str, str, str]:
    """(header, body, footer) text of a WhatsApp template, or the email's subject and text."""
    if template.channel == "email":
        text = template.body_text or _html_to_text(template.body_html or "")
        return template.subject or "", text, ""
    parts = template.components or {}
    header = parts.get("header")
    header_text = str(header.get("text") or "") if isinstance(header, dict) else ""
    if isinstance(header, dict) and header.get("type") not in (None, "text", "none"):
        header_text = ""
    footer = parts.get("footer")
    footer_text = footer if isinstance(footer, str) else ""
    if isinstance(footer, dict):
        footer_text = str(footer.get("text") or "")
    body = parts.get("body")
    body_text = body if isinstance(body, str) else ""
    if isinstance(body, dict):
        body_text = str(body.get("text") or "")
    return header_text, body_text, footer_text


def placeholders(template: MessageTemplate) -> tuple[list[str], list[str]]:
    """The template's {{n}} positions (each needs a variable chosen) and named CRM variables."""
    _, body, _ = template_body(template)
    positions = sorted({m for m in POSITIONAL.findall(body)}, key=int)
    named: list[str] = []
    for key in NAMED.findall(body):
        if key not in named:
            named.append(key)
    return positions, named


def _html_to_text(html: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", html)
    text = re.sub(r"<[^>]+>", "", text)
    for entity, char in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">")):
        text = text.replace(entity, char)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


async def template_mapping(db: AsyncSession, template: MessageTemplate) -> list[dict[str, str]]:
    rows = (
        await db.scalars(
            select(TemplateParameter)
            .where(TemplateParameter.template_id == template.id)
            .order_by(TemplateParameter.position)
        )
    ).all()
    return [
        {"field": r.crm_field, "fallback": r.fallback_value}
        for r in rows
        if not r.param_name.startswith("header_")
    ]


async def render(
    db: AsyncSession,
    kind: str,
    template: MessageTemplate | None,
    config: dict[str, Any],
    values: dict[str, str],
    *,
    window_open: bool,
) -> Rendered:
    """The text a step sends, with every variable filled in."""
    missing: list[str] = []
    if kind == "email":
        subject, body, _ = template_body(template) if template else ("", "", "")
        subject = str(config.get("subject") or "").strip() or subject
        return Rendered(
            "email", fill(subject, values, missing), fill(body, values, missing), [], missing
        )
    text = str(config.get("text") or "").strip()
    if text and (window_open or template is None):
        return Rendered("text", "", fill(text, values, missing), [], missing)
    if template is None:
        return Rendered("text", "", "", [], ["message"])
    header, body, footer = template_body(template)
    positions, named = placeholders(template)
    chosen = [str(p) for p in config.get("parameters") or []]
    mapping = await template_mapping(db, template)
    params: list[str] = []
    if positions:
        for index, _ in enumerate(positions):
            if index < len(chosen) and chosen[index]:
                key, fallback = chosen[index], ""
            elif index < len(mapping):
                key, fallback = mapping[index]["field"], mapping[index]["fallback"]
            else:
                key, fallback = "", ""
            value = values.get(key, "") or fallback
            if not value:
                missing.append(key or f"{{{{{index + 1}}}}}")
            params.append(value)
        shown = POSITIONAL.sub(
            lambda m: params[int(m[1]) - 1] if int(m[1]) <= len(params) else "", body
        )
    else:
        params = [values.get(key, "") for key in named]
        missing += [key for key, value in zip(named, params, strict=True) if not value]
        shown = fill(body, values, [])
    full = "\n".join(filter(None, [fill(header, values, missing), shown, fill(footer, values, [])]))
    return Rendered("template", "", full, params, missing)


# --- Sending -------------------------------------------------------------------------------


async def channel_account(
    db: AsyncSession, channel: str, chosen: str | None
) -> WhatsAppConnection | None:
    """The number or mailbox a sequence sends from: the one chosen, else the company default."""
    query = select(WhatsAppConnection).where(WhatsAppConnection.channel == channel)
    if chosen:
        query = query.where(WhatsAppConnection.connection_id == int(chosen))
    row = await db.scalar(
        query.order_by(WhatsAppConnection.is_default.desc(), WhatsAppConnection.id).limit(1)
    )
    return row


async def is_connected(db: AsyncSession, account: WhatsAppConnection) -> bool:
    status = await db.scalar(
        select(SourceConnection.status).where(SourceConnection.id == account.connection_id)
    )
    return status == "connected"


async def thread_for(
    db: AsyncSession, account: WhatsAppConnection, contact: Contact, lead: Lead | None
) -> Conversation:
    from janus_api.whatsapp.service import get_or_create_conversation

    thread = await get_or_create_conversation(
        db, contact.tenant_id, account.connection_id, contact.id
    )
    if thread.lead_id is None and lead is not None:
        thread.lead_id, thread.crm_id = lead.id, lead.crm_id
    return thread


def window_open(thread: Conversation | None) -> bool:
    return bool(
        thread is not None
        and thread.last_inbound_at is not None
        and thread.last_inbound_at + timedelta(hours=24) > now()
    )


async def _put(
    db: AsyncSession,
    thread: Conversation,
    *,
    kind: str,
    body: str,
    payload: dict[str, Any],
    sender_id: int | None,
    client_key: str,
    label: str,
) -> int:
    callback = random_token()
    payload["biz_opaque_callback_data"] = callback
    inserted = await db.scalar(
        insert(Message)
        .values(
            tenant_id=thread.tenant_id,
            connection_id=thread.connection_id,
            conversation_id=thread.id,
            direction="outbound",
            kind=kind,
            body=body[:12000],
            payload=payload,
            callback_token=callback,
            client_key=client_key,
            sender_id=sender_id,
            status="queued",
            subject=str(payload.get("subject") or "")[:500] or None,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "conversation_id", "client_key"])
        .returning(Message.id)
    )
    if inserted is None:
        existing = await db.scalar(
            select(Message.id).where(
                Message.tenant_id == thread.tenant_id,
                Message.conversation_id == thread.id,
                Message.client_key == client_key,
            )
        )
        assert existing is not None
        return int(existing)
    thread.last_message_at = now()
    thread.last_message_body = (body or str(payload.get("subject") or ""))[:200]
    routing.system_event(db, thread, f"{label} sent an automatic message", "automation")
    await db.flush()
    return int(inserted)


async def _consent_check(db: AsyncSession, contact: Contact, purpose: str) -> None:
    """A person who withdrew consent for this purpose is not sent to (DPDP consent log)."""
    from janus_api.privacy.consent import withdrawn

    if await withdrawn(db, contact.tenant_id, contact.id, purpose):
        what = "WhatsApp messages" if purpose == "whatsapp" else "marketing email"
        raise StepError("consent_withdrawn", f"The customer withdrew consent for {what}.", "skip")


async def send_whatsapp(
    db: AsyncSession,
    *,
    account: WhatsAppConnection,
    thread: Conversation,
    contact: Contact,
    template: MessageTemplate | None,
    config: dict[str, Any],
    values: dict[str, str],
    sender_id: int | None,
    client_key: str,
    marks: dict[str, Any],
    label: str,
) -> int:
    if not await is_connected(db, account):
        raise StepError("whatsapp_not_ready", "The sequence's WhatsApp number is not connected.")
    try:
        reach = identity.recipient(account, thread, contact)
    except ApiError as error:
        raise StepError(error.code, error.message, "skip") from error
    await _consent_check(db, contact, "whatsapp")
    capabilities = providers.capabilities(account.provider)
    open_now = window_open(thread)
    text = str(config.get("text") or "").strip()
    if text and open_now:
        if "session" not in capabilities:
            raise StepError("provider_unsupported", "This number cannot send replies.")
        rendered = await render(db, "whatsapp", None, config, values, window_open=True)
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            **reach,
            "type": "text",
            "text": {"body": rendered.body, "preview_url": False},
            **marks,
        }
        return await _put(
            db,
            thread,
            kind="text",
            body=rendered.body,
            payload=payload,
            sender_id=sender_id,
            client_key=client_key,
            label=label,
        )
    if template is None:
        raise StepError(
            "window_closed",
            "The customer has not written in the last 24 hours, and this step has no template.",
            "skip",
        )
    if template.status != "approved" or template.channel != "whatsapp":
        raise StepError("template_unavailable", "The step's template is not approved by Meta.")
    if "templates" not in capabilities:
        raise StepError("provider_unsupported", "This number cannot send templates.")
    if not contact.whatsapp_opt_in:
        raise StepError(
            "whatsapp_opt_in_required", "The customer has no recorded WhatsApp opt-in.", "skip"
        )
    rendered = await render(
        db, "whatsapp", template, {**config, "text": ""}, values, window_open=False
    )
    try:
        live = await providers.get(account.provider).templates(
            providers.account_for(account), name=template.name
        )
    except ApiError as error:
        raise StepError(error.code, error.message, "retry") from error
    match = next(
        (t for t in live if t.name == template.name and t.language == template.language), None
    )
    if match is None or match.parameterCount != len(rendered.parameters):
        raise StepError(
            "template_unavailable", "Meta no longer has this template approved as it was built."
        )
    body = re.sub(
        r"\{\{(\d+)\}\}",
        lambda m: (
            rendered.parameters[int(m[1]) - 1] if int(m[1]) <= len(rendered.parameters) else ""
        ),
        match.body,
    )
    body = "\n".join(filter(None, [match.header, body, match.footer]))
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        **reach,
        "type": "template",
        "template": {
            "name": match.name,
            "language": {"code": match.language},
            **(
                {
                    "components": [
                        {
                            "type": "body",
                            "parameters": [
                                {"type": "text", "text": p} for p in rendered.parameters
                            ],
                        }
                    ]
                }
                if rendered.parameters
                else {}
            ),
        },
        **marks,
    }
    return await _put(
        db,
        thread,
        kind="template",
        body=body,
        payload=payload,
        sender_id=sender_id,
        client_key=client_key,
        label=label,
    )


async def send_email(
    db: AsyncSession,
    *,
    account: WhatsAppConnection,
    thread: Conversation,
    contact: Contact,
    template: MessageTemplate | None,
    config: dict[str, Any],
    values: dict[str, str],
    sender_id: int | None,
    client_key: str,
    marks: dict[str, Any],
    label: str,
    first: bool,
) -> int:
    from janus_api.channels.outbound import build_email_headers
    from janus_api.channels.unsubscribe import unsubscribe_links

    if not await is_connected(db, account):
        raise StepError("mailbox_not_ready", "The sequence's mailbox is not connected.")
    if not contact.email:
        raise StepError("email_required", "The customer has no email address.", "skip")
    await _consent_check(db, contact, "marketing_email")
    if template is None or template.channel != "email" or template.archived_at is not None:
        raise StepError("template_unavailable", "The step's email template is missing.")
    one_click, page = unsubscribe_links(contact.tenant_id, contact.id)
    rendered = await render(db, "email", template, config, {**values}, window_open=False)
    body = UNSUBSCRIBE.sub(page, rendered.body)
    if page not in body:
        body = f"{body}\n\n—\nDon't want these emails? Unsubscribe: {page}"
    domain = (account.provider_config.get("from_address", "").rsplit("@", 1) + ["janus.local"])[1]
    subject = rendered.subject
    threaded = bool(config.get("threaded", True)) and not first
    last = None
    if threaded and thread.subject:
        subject = (
            thread.subject if thread.subject.lower().startswith("re:") else f"Re: {thread.subject}"
        )
    if threaded:
        last = await db.scalar(
            select(Message.payload["message_id"].astext)
            .where(
                Message.conversation_id == thread.id,
                Message.direction == "outbound",
                Message.kind == "email",
            )
            .order_by(Message.id.desc())
            .limit(1)
        )
    subject = (subject or f"Message from {account.verified_name or account.label}")[:500]
    if not thread.subject:
        thread.subject = subject
    payload: dict[str, Any] = {
        "type": "email",
        "to": contact.email,
        "subject": subject,
        "text": body,
        "message_id": f"<janus.{random_token()[:24]}@{domain}>",
        "headers": build_email_headers(True, one_click, ""),
        **({"in_reply_to": last, "references": last} if last else {}),
        **marks,
    }
    return await _put(
        db,
        thread,
        kind="email",
        body=body,
        payload=payload,
        sender_id=sender_id,
        client_key=client_key,
        label=label,
    )


def variable_label(key: str) -> str:
    found = VARIABLE_BY_KEY.get(key)
    return f"{found['group']} {found['label'].lower()}" if found else key
