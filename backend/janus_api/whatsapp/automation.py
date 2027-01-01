"""Customer chats in workflows: the facts a chat gives a run ({{chat.name}} …), the events that
start runs, and the steps that act on a chat.

An automatic reply is marked as such in the thread and does not count as the team answering, so
reply targets and no-reply reassigning still apply until a person replies. By default a workflow
sends at most one automatic message per chat per day, so a busy chat never becomes a flood.
"""

import re
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.core.errors import ApiError
from janus_api.core.security import now, random_token
from janus_api.crm.models import Contact, Lead
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp import identity, providers, routing
from janus_api.whatsapp.models import (
    Conversation,
    ConversationTag,
    ConversationTagLink,
    Message,
    WhatsAppConnection,
)

CLOSE_REASONS = {"resolved", "deal_won", "deal_lost", "no_response", "spam", "duplicate", "other"}


class ChatStepError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


async def chat_values(db: AsyncSession, tenant_id: int, chat_id: int) -> dict[str, Any] | None:
    """What a step may say about the chat: {{chat.name}}, {{chat.message}} …"""
    row = (
        await db.execute(
            select(Conversation, Contact, WhatsAppConnection)
            .join(Contact, Contact.id == Conversation.contact_id)
            .join(
                WhatsAppConnection, WhatsAppConnection.connection_id == Conversation.connection_id
            )
            .where(Conversation.tenant_id == tenant_id, Conversation.id == chat_id)
        )
    ).first()
    if row is None:
        return None
    thread, contact, account = row
    latest = await db.scalar(
        select(Message.body)
        .where(Message.conversation_id == thread.id, Message.direction == "inbound")
        .order_by(Message.id.desc())
        .limit(1)
    )
    first_name = (contact.name or "").split(" ")[0]
    return {
        "id": thread.id,
        "name": contact.name or "there",
        "first_name": first_name or "there",
        "phone": contact.phone_e164 or "",
        "email": contact.email or "",
        "company": contact.company or "",
        "message": (latest or "")[:500],
        "subject": thread.subject or "",
        "number": account.label or account.display_phone,
        "channel": "Email" if account.channel == "email" else "WhatsApp",
        "assignee": await routing.name_of(db, thread.assigned_user_id)
        if thread.assigned_user_id
        else "nobody yet",
        "status": thread.status,
        "reason": (thread.closed_reason or "").replace("_", " "),
    }


async def fire(
    db: AsyncSession,
    thread: Conversation,
    event: str,
    *,
    text: str = "",
    reason: str = "",
) -> None:
    """Starts the workflows a chat event triggers (filtered by keyword, number, hours, reason)."""
    from janus_api.business.engine import enqueue_event

    ref = {"conversation_id": thread.id}
    if thread.lead_id:
        ref["lead_id"] = thread.lead_id
    await enqueue_event(
        db,
        thread.tenant_id,
        event,
        ref,
        {"text": text, "number_id": thread.connection_id, "reason": reason, "at": now()},
    )


async def _load(
    db: AsyncSession, tenant_id: int, chat_id: int
) -> tuple[Conversation, Contact, WhatsAppConnection]:
    row = (
        await db.execute(
            select(Conversation, Contact, WhatsAppConnection)
            .join(Contact, Contact.id == Conversation.contact_id)
            .join(
                WhatsAppConnection, WhatsAppConnection.connection_id == Conversation.connection_id
            )
            .where(Conversation.tenant_id == tenant_id, Conversation.id == chat_id)
            .with_for_update(of=Conversation)
        )
    ).first()
    if row is None:
        raise ChatStepError("record_missing", "The chat no longer exists.")
    return row[0], row[1], row[2]


async def _workflow_name(db: AsyncSession, run: Any) -> str:
    from janus_api.business.models import AutomationWorkflow

    name = await db.scalar(
        select(AutomationWorkflow.name).where(AutomationWorkflow.id == run.workflow_id)
    )
    return str(name or "a workflow")


async def run_step(
    db: AsyncSession,
    action: str,
    tenant_id: int,
    chat_id: int,
    config: dict[str, Any],
    user_id: int,
    permissions: set[str],
    run: Any,
) -> dict[str, Any]:
    if "leads:write" not in permissions:
        raise ChatStepError("forbidden", "The person this run acts for cannot work on chats.")
    thread, contact, account = await _load(db, tenant_id, chat_id)
    flow = await _workflow_name(db, run)
    if action == "send_chat_message":
        return await _send(db, thread, contact, account, config, user_id, run, flow)
    if action == "assign_chat":
        return await _assign(db, thread, account, config, flow)
    if action == "add_chat_note":
        body = str(config.get("note") or "").strip()[:4000]
        db.add(
            Message(
                tenant_id=tenant_id,
                connection_id=thread.connection_id,
                conversation_id=thread.id,
                direction="note",
                kind="note",
                body=body,
                payload={"mentions": [], "workflow_name": flow},
                status="internal",
            )
        )
        await db.flush()
        return {"detail": "Added a note", "output": {"chatId": thread.id}}
    if action == "tag_chat":
        name = str(config.get("tagName") or "").strip()[:50]
        tag = await db.scalar(
            select(ConversationTag).where(
                ConversationTag.tenant_id == tenant_id, ConversationTag.name == name
            )
        )
        if tag is None:
            tag = ConversationTag(tenant_id=tenant_id, name=name, color="gray")
            db.add(tag)
            await db.flush()
        await db.execute(
            insert(ConversationTagLink)
            .values(tenant_id=tenant_id, conversation_id=thread.id, tag_id=tag.id)
            .on_conflict_do_nothing(index_elements=["conversation_id", "tag_id"])
        )
        return {"detail": f"Tagged “{name}”", "output": {"chatId": thread.id}}
    if action == "close_chat":
        reason = str(config.get("reason") or "")
        if reason not in CLOSE_REASONS:
            raise ChatStepError("missing_config", "Choose why the chat is closed.")
        if thread.status == "closed":
            return {"detail": "Already closed", "output": {"chatId": thread.id}}
        thread.status, thread.snoozed_until = "closed", None
        thread.closed_reason, thread.closed_at = reason, now()
        routing.system_event(
            db, thread, f"Workflow “{flow}” closed this chat: {reason.replace('_', ' ')}", "status"
        )
        await db.flush()
        return {"detail": "Closed the chat", "output": {"chatId": thread.id}}
    if action == "summarize_chat":
        from janus_api.crm import field_security
        from janus_api.whatsapp import assist

        # Read by everyone on the chat: written from what the person the run acts as sees, like a
        # note's own text, and shown to each reader without what their role hides.
        hidden = await field_security.hidden_for(db, tenant_id, user_id)
        try:
            summary = await assist.summarize(db, thread, hidden)
        except ApiError as error:
            raise ChatStepError(error.code, error.message) from error
        db.add(
            Message(
                tenant_id=tenant_id,
                connection_id=thread.connection_id,
                conversation_id=thread.id,
                direction="note",
                kind="note",
                body=f"Summary (AI):\n{summary}"[:4000],
                payload={"mentions": [], "workflow_name": flow, "ai": True},
                status="internal",
            )
        )
        await db.flush()
        return {"detail": "Saved an AI summary as a note", "output": {"chatId": thread.id}}
    raise ChatStepError("unsupported_step", "Janus does not carry out this chat step.")


async def _assign(
    db: AsyncSession,
    thread: Conversation,
    account: WhatsAppConnection,
    config: dict[str, Any],
    flow: str,
) -> dict[str, Any]:
    target = str(config.get("assignTo") or "")
    lead = await db.get(Lead, thread.lead_id) if thread.lead_id else None
    if target == "round_robin":
        # Someone other than the current person: their lead ownership does not keep it with them.
        current = thread.assigned_user_id
        candidate = lead if lead is not None and lead.owner_id != current else None
        user, _, _ = await routing.pick(
            db, account, thread, candidate, thread.last_message_body or ""
        )
        if user is None:
            return {"detail": "Nobody is available; left as it was", "output": {}}
    elif target.isdigit():
        from janus_api.org.service import active_member

        user = int(target)
        if not await active_member(db, thread.tenant_id, user):
            raise ChatStepError("not_in_company", "That person is no longer in the company.")
    else:
        raise ChatStepError("missing_config", "Choose who gets the chat.")
    if user == thread.assigned_user_id:
        return {"detail": "Already with them", "output": {"userId": user}}
    await routing.assign(db, thread, user, "kept", lead=lead)
    routing.system_event(
        db,
        thread,
        f"Workflow “{flow}” assigned this to {await routing.name_of(db, user)}",
        "assigned",
    )
    await db.flush()
    return {"detail": f"Assigned to user {user}", "output": {"userId": user}}


def _reach(account: WhatsAppConnection, thread: Conversation, contact: Contact) -> dict[str, str]:
    try:
        return identity.recipient(account, thread, contact)
    except ApiError as error:
        raise ChatStepError(error.code, error.message) from error


async def _send(
    db: AsyncSession,
    thread: Conversation,
    contact: Contact,
    account: WhatsAppConnection,
    config: dict[str, Any],
    user_id: int,
    run: Any,
    flow: str,
) -> dict[str, Any]:
    status = await db.scalar(
        select(SourceConnection.status).where(SourceConnection.id == thread.connection_id)
    )
    if status != "connected":
        raise ChatStepError("whatsapp_not_ready", "This number or inbox is not connected.")
    if contact.do_not_contact or thread.opted_out_at is not None:
        return {"detail": "Not sent: the customer asked not to be contacted", "output": {}}
    from janus_api.privacy.consent import withdrawn

    purpose = "marketing_email" if account.channel == "email" else "whatsapp"
    if await withdrawn(db, contact.tenant_id, contact.id, purpose):
        return {"detail": "Not sent: the customer withdrew consent for this channel", "output": {}}
    if config.get("oncePerDay", True) is not False:
        already = await db.scalar(
            select(func.count(Message.id)).where(
                Message.conversation_id == thread.id,
                Message.direction == "outbound",
                Message.payload["workflow_id"].astext == str(run.workflow_id),
                Message.created_at > now() - timedelta(hours=24),
            )
        )
        if already:
            return {
                "detail": "Skipped: this workflow already messaged this chat today",
                "output": {},
            }
    capabilities = providers.capabilities(account.provider)
    text = str(config.get("message") or "").strip()
    callback = random_token()
    marks = {"workflow_id": str(run.workflow_id), "workflow_name": flow}
    if account.channel == "email":
        if not contact.email:
            raise ChatStepError("email_required", "The customer has no email address.")
        subject = str(config.get("subject") or "").strip()
        if not subject and thread.subject:
            subject = (
                thread.subject
                if thread.subject.lower().startswith("re:")
                else f"Re: {thread.subject}"
            )
        domain = (account.provider_config.get("from_address", "").rsplit("@", 1) + ["janus.local"])[
            1
        ]
        last = await db.scalar(
            select(Message.provider_id)
            .where(
                Message.conversation_id == thread.id,
                Message.direction == "inbound",
                Message.kind == "email",
            )
            .order_by(Message.id.desc())
            .limit(1)
        )
        kind = "email"
        payload: dict[str, Any] = {
            "type": "email",
            "to": contact.email,
            "subject": (subject or f"Message from {account.verified_name or account.label}")[:500],
            "text": text,
            "message_id": f"<janus.{random_token()[:24]}@{domain}>",
            **({"in_reply_to": last, "references": last} if last else {}),
            **marks,
        }
        body = text
    elif config.get("templateName"):
        if "templates" not in capabilities:
            raise ChatStepError("provider_unsupported", "This number cannot send templates.")
        if not contact.whatsapp_opt_in:
            raise ChatStepError(
                "whatsapp_opt_in_required", "The customer has no recorded WhatsApp opt-in."
            )
        name, language = str(config["templateName"]), str(config.get("language") or "")
        params = [str(p) for p in config.get("parameters") or []]
        try:
            options = await providers.get(account.provider).templates(
                providers.account_for(account), name=name
            )
        except ApiError as error:
            raise ChatStepError(error.code, error.message) from error
        template = next(
            (t for t in options if t.name == name and (not language or t.language == language)),
            None,
        )
        if template is None or template.parameterCount != len(params):
            raise ChatStepError(
                "template_unavailable", "The template is not approved or its values do not fit."
            )
        rendered = re.sub(r"\{\{(\d+)\}\}", lambda m: params[int(m[1]) - 1], template.body)
        body = "\n".join(filter(None, [template.header, rendered, template.footer]))
        kind = "template"
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            **_reach(account, thread, contact),
            "type": "template",
            "template": {
                "name": template.name,
                "language": {"code": template.language},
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
        if "session" not in capabilities:
            raise ChatStepError("provider_unsupported", "This number cannot send replies.")
        if thread.last_inbound_at is None or thread.last_inbound_at + timedelta(hours=24) <= now():
            raise ChatStepError(
                "template_required",
                "The 24-hour reply window is closed: choose a template for this step.",
            )
        kind, body = "text", text
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            **_reach(account, thread, contact),
            "type": "text",
            "text": {"body": text, "preview_url": False},
            **marks,
        }
    if not body.strip():
        raise ChatStepError("missing_config", "Write the message for this step.")
    payload["biz_opaque_callback_data"] = callback
    message = Message(
        tenant_id=thread.tenant_id,
        connection_id=thread.connection_id,
        conversation_id=thread.id,
        direction="outbound",
        kind=kind,
        body=body[:12000],
        payload=payload,
        callback_token=callback,
        client_key=f"wf:{run.id}:{random_token()[:12]}",
        sender_id=user_id,
        status="queued",
        subject=str(payload.get("subject") or "")[:500] or None,
    )
    db.add(message)
    thread.last_message_at = now()
    thread.last_message_body = body[:200]
    routing.system_event(db, thread, f"Workflow “{flow}” sent an automatic message", "automation")
    await db.flush()
    record(
        db,
        "whatsapp.automation_message",
        user_id=user_id,
        tenant_id=thread.tenant_id,
        details={"message_id": message.id, "execution_id": run.id},
    )
    return {"detail": "Queued an automatic message", "output": {"messageId": message.id}}
