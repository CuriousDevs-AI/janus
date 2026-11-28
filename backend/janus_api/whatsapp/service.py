import hashlib
import json
import re
from datetime import timedelta

from cryptography.fernet import InvalidToken
from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core import paging
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, digest, now, random_token
from janus_api.crm.models import Contact, Lead
from janus_api.crm.service import get_contact, visible_owners
from janus_api.org.service import lock_workspace
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp import meta, schemas
from janus_api.whatsapp.models import (
    Conversation,
    ConversationNote,
    ConversationTag,
    ConversationTagLink,
    Message,
    QuickReply,
    WhatsAppConnection,
)


def decrypt(value: str) -> str:
    try:
        return cipher().decrypt(value.encode()).decode()
    except InvalidToken as error:
        raise ApiError(
            "encryption_unavailable", "WhatsApp credentials could not be decrypted.", 503
        ) from error


async def connection(db: AsyncSession) -> WhatsAppConnection:
    row = await db.scalar(select(WhatsAppConnection))
    if row is None:
        raise ApiError(
            "whatsapp_not_connected", "Connect WhatsApp Business in Lead Sources first.", 404
        )
    return row


async def connection_out(
    db: AsyncSession, row: WhatsAppConnection, token: str | None = None
) -> schemas.ConnectionOut:
    source = await db.get(SourceConnection, row.connection_id)
    assert source is not None
    return schemas.ConnectionOut(
        id=str(source.id),
        wabaId=row.waba_id,
        phoneNumberId=row.phone_number_id,
        displayPhone=row.display_phone,
        verifiedName=row.verified_name,
        status=source.status,
        callbackUrl=f"{str(get_settings().public_api_url).rstrip('/')}/v1/ingest/whatsapp/{source.public_key}",
        webhookVerifiedAt=row.webhook_verified_at,
        verifyToken=token,
    )


async def configure(
    db: AsyncSession, actor: Actor, data: schemas.ConnectionInput, ip: str
) -> schemas.ConnectionOut:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    row = await db.scalar(select(WhatsAppConnection))
    if row and (row.phone_number_id != data.phoneNumberId or row.waba_id != data.wabaId):
        raise ApiError(
            "number_change_unsupported",
            "This workspace already has a WhatsApp number. Number migration is not supported yet.",
            409,
        )
    phones = await meta.request(
        "GET",
        f"{data.wabaId}/phone_numbers",
        data.accessToken.get_secret_value(),
        params={"fields": "id,display_phone_number,verified_name", "limit": "100"},
    )
    phone = next(
        (
            p
            for p in phones.get("data", [])
            if isinstance(p, dict) and p.get("id") == data.phoneNumberId
        ),
        None,
    )
    if phone is None:
        raise ApiError(
            "phone_not_found",
            "This phone number was not found in the supplied WhatsApp Business Account.",
            422,
        )
    if row:
        source = await db.get(SourceConnection, row.connection_id)
        assert source is not None
    else:
        source = SourceConnection(
            tenant_id=tenant_id,
            name="WhatsApp Business",
            description="Meta WhatsApp Cloud API",
            kind="oauth",
            preset="custom",
            field_mapping=[],
            public_key=random_token(),
            secret_encrypted=None,
            owner_id=actor.user.id,
            allowed_origins=[],
        )
        db.add(source)
        await db.flush()
        row = WhatsAppConnection(
            tenant_id=tenant_id,
            connection_id=source.id,
            waba_id=data.wabaId,
            phone_number_id=data.phoneNumberId,
        )
        db.add(row)
    verify_token = random_token()
    source.status = "available"
    row.access_token_encrypted = (
        cipher().encrypt(data.accessToken.get_secret_value().encode()).decode()
    )
    row.app_secret_encrypted = cipher().encrypt(data.appSecret.get_secret_value().encode()).decode()
    row.verify_token_hash = digest(verify_token)
    row.webhook_verified_at = None
    row.display_phone = str(phone.get("display_phone_number", ""))[:80]
    row.verified_name = str(phone.get("verified_name", ""))[:200]
    await db.flush()
    record(
        db,
        "whatsapp.configured",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": source.id},
    )
    return await connection_out(db, row, verify_token)


async def ensure_ready(db: AsyncSession) -> WhatsAppConnection:
    row = await connection(db)
    status = await db.scalar(
        select(SourceConnection.status).where(SourceConnection.id == row.connection_id)
    )
    if status != "connected" or not row.webhook_verified_at:
        raise ApiError(
            "whatsapp_not_ready", "Verify the WhatsApp callback in Meta before sending.", 409
        )
    return row


async def get_or_create_conversation(
    db: AsyncSession, tenant_id: int, connection_id: int, contact_id: int
) -> Conversation:
    await db.execute(
        insert(Conversation)
        .values(tenant_id=tenant_id, connection_id=connection_id, contact_id=contact_id)
        .on_conflict_do_nothing(index_elements=["tenant_id", "connection_id", "contact_id"])
    )
    return (
        await db.scalars(
            select(Conversation)
            .where(
                Conversation.connection_id == connection_id, Conversation.contact_id == contact_id
            )
            .with_for_update()
        )
    ).one()


async def open_conversation(
    db: AsyncSession, actor: Actor, contact_id: int
) -> schemas.ConversationOut:
    contact = await get_contact(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )
    if not contact.phone:
        raise ApiError(
            "phone_required", "This customer needs a phone number before using WhatsApp.", 422
        )
    row = await ensure_ready(db)
    thread = await get_or_create_conversation(
        db, actor.session.tenant_id, row.connection_id, contact_id
    )
    return (await conversations(db, actor, conversation_id=thread.id))[0]


async def conversations(
    db: AsyncSession,
    actor: Actor,
    *,
    before_id: int = 0,
    limit: int = 50,
    conversation_id: int | None = None,
    contact_id: int | None = None,
) -> list[schemas.ConversationOut]:
    owners = await visible_owners(db, actor.session.tenant_id, actor.user.id, actor.permissions)
    visible = select(Lead.id).where(
        Lead.contact_id == Conversation.contact_id,
        Lead.tenant_id == actor.session.tenant_id,
    )
    if owners is not None:
        visible = visible.where(Lead.owner_id.in_(owners))
    primary_lead = (
        select(Lead.owner_id)
        .where(
            Lead.contact_id == Conversation.contact_id,
            Lead.tenant_id == actor.session.tenant_id,
        )
        .order_by(Lead.id.desc())
        .limit(1)
        .correlate(Conversation)
        .scalar_subquery()
        .label("lead_owner_id")
    )
    LeadOwner = aliased(User, name="lead_owner")
    AssignedUser = aliased(User, name="assigned_user")
    query = (
        select(
            Conversation,
            Contact,
            primary_lead,
            LeadOwner.name.label("owner_name"),
            AssignedUser.name.label("assigned_user_name"),
        )
        .join(Contact, Contact.id == Conversation.contact_id)
        .outerjoin(LeadOwner, LeadOwner.id == primary_lead)
        .outerjoin(AssignedUser, AssignedUser.id == Conversation.assigned_user_id)
        # Visible when the person can see the customer's lead, or the chat is assigned to them.
        .where(or_(visible.exists(), Conversation.assigned_user_id == actor.user.id))
    )
    if conversation_id is not None:
        query = query.where(Conversation.id == conversation_id)
    if contact_id is not None:
        query = query.where(Conversation.contact_id == contact_id)
    # Latest message first; "Older" continues after the given chat in that same order.
    keys = [
        paging.SortKey(Conversation.last_message_at, descending=True),
        paging.SortKey(Conversation.id, descending=True),
    ]
    if before_id:
        anchor = (
            await db.execute(
                select(Conversation.last_message_at, Conversation.id).where(
                    Conversation.tenant_id == actor.session.tenant_id,
                    Conversation.id == before_id,
                )
            )
        ).first()
        if anchor is None:
            raise paging.missing_anchor()
        query = query.where(paging.after(keys, list(anchor)))
    rows = (await db.execute(query.order_by(*paging.order_by(keys)).limit(limit))).all()
    conv_ids = [r[0].id for r in rows]
    tag_rows = (
        (
            await db.execute(
                select(ConversationTagLink.conversation_id, ConversationTag)
                .join(ConversationTag, ConversationTag.id == ConversationTagLink.tag_id)
                .where(ConversationTagLink.conversation_id.in_(conv_ids))
            )
        ).all()
        if conv_ids
        else []
    )
    tags_by_conv: dict[int, list[schemas.TagOut]] = {}
    for link_conv_id, tag in tag_rows:
        tags_by_conv.setdefault(link_conv_id, []).append(
            schemas.TagOut(id=str(tag.id), name=tag.name, color=tag.color)
        )
    return [
        schemas.ConversationOut(
            id=str(c.id),
            contactId=str(p.id),
            name=p.name,
            phone=p.phone_e164,
            company=p.company,
            ownerId=str(lead_owner_id) if lead_owner_id else None,
            ownerName=owner_name,
            status=c.status,
            assignedUserId=str(c.assigned_user_id) if c.assigned_user_id else None,
            assignedUserName=assigned_user_name,
            unreadCount=c.unread_count,
            priority=c.priority,
            lastMessageBody=c.last_message_body,
            whatsappOptIn=p.whatsapp_opt_in,
            doNotContact=p.do_not_contact,
            consentSource=p.consent_source,
            consentUpdatedAt=p.consent_updated_at,
            lastMessageAt=c.last_message_at,
            lastInboundAt=c.last_inbound_at,
            replyWindowEndsAt=c.last_inbound_at + timedelta(hours=24)
            if c.last_inbound_at
            else None,
            tags=tags_by_conv.get(c.id, []),
        )
        for c, p, lead_owner_id, owner_name, assigned_user_name in rows
    ]


async def get_conversation(db: AsyncSession, actor: Actor, conversation_id: int) -> Conversation:
    if not await conversations(db, actor, conversation_id=conversation_id):
        raise ApiError("not_found", "Conversation not found.", 404)
    row = await db.get(Conversation, conversation_id)
    assert row is not None
    return row


def message_out(row: Message) -> schemas.MessageOut:
    return schemas.MessageOut(
        id=str(row.id),
        direction=row.direction,
        kind=row.kind,
        body=row.body,
        status=row.status,
        errorCode=row.error_code,
        createdAt=row.created_at,
    )


async def messages(
    db: AsyncSession, actor: Actor, conversation_id: int, before_id: int, limit: int
) -> list[schemas.MessageOut]:
    await get_conversation(db, actor, conversation_id)
    query = select(Message).where(Message.conversation_id == conversation_id)
    if before_id:
        query = query.where(Message.id < before_id)
    rows = (await db.scalars(query.order_by(Message.id.desc()).limit(limit))).all()
    return [message_out(row) for row in reversed(rows)]


async def queue_message(
    db: AsyncSession,
    actor: Actor,
    conversation_id: int,
    data: schemas.SendMessage,
    key: str,
    ip: str,
) -> schemas.MessageOut:
    if not actor.user.email_verified_at:
        raise ApiError("email_unverified", "Verify your email before sending messages.", 403)
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", key):
        raise ApiError("idempotency_required", "Provide a stable Idempotency-Key.", 422)
    thread = await get_conversation(db, actor, conversation_id)
    # Serialize only this conversation while reserving the outgoing idempotency key.
    await db.refresh(thread, with_for_update=True)
    fingerprint = hashlib.sha256(json.dumps(data.model_dump(), sort_keys=True).encode()).hexdigest()
    existing = await db.scalar(
        select(Message).where(Message.conversation_id == thread.id, Message.client_key == key)
    )
    if existing:
        if existing.request_hash != fingerprint:
            raise ApiError("idempotency_conflict", "This key was used for another message.", 409)
        return message_out(existing)
    row = await ensure_ready(db)
    contact = await db.get(Contact, thread.contact_id)
    assert contact is not None
    if not contact.phone_e164:
        raise ApiError("phone_required", "The customer has no phone number.", 422)
    if contact.do_not_contact:
        raise ApiError(
            "do_not_contact",
            "This customer is suppressed from outbound communication.",
            409,
        )
    if data.kind == "template" and not contact.whatsapp_opt_in:
        raise ApiError(
            "whatsapp_opt_in_required",
            "Record WhatsApp opt-in before sending a template message.",
            409,
        )
    body = data.body.strip()
    payload: dict[str, object] = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": contact.phone_e164.lstrip("+"),
        "type": data.kind,
    }
    if data.kind == "text":
        if thread.last_inbound_at is None or thread.last_inbound_at + timedelta(hours=24) <= now():
            raise ApiError(
                "template_required",
                "Use an approved template outside the 24-hour reply window.",
                422,
            )
        payload["text"] = {"body": body, "preview_url": False}
    else:
        options = await meta.templates(
            row.waba_id, decrypt(row.access_token_encrypted), name=data.templateName
        )
        template = next(
            (t for t in options if t.name == data.templateName and t.language == data.language),
            None,
        )
        if template is None or template.parameterCount != len(data.parameters):
            raise ApiError(
                "template_unavailable",
                "Choose an approved text template and fill every parameter.",
                422,
            )
        # Single substitution pass: parameter text cannot introduce another placeholder.
        body = re.sub(r"\{\{(\d+)\}\}", lambda m: data.parameters[int(m[1]) - 1], template.body)
        body = "\n".join(filter(None, [template.header, body, template.footer]))
        if len(body) > 12000:
            raise ApiError("message_too_long", "The rendered template is too long.", 422)
        payload["template"] = {
            "name": template.name,
            "language": {"code": template.language},
            **(
                {
                    "components": [
                        {
                            "type": "body",
                            "parameters": [{"type": "text", "text": p} for p in data.parameters],
                        }
                    ]
                }
                if data.parameters
                else {}
            ),
        }
    callback = random_token()
    payload["biz_opaque_callback_data"] = callback
    message = Message(
        tenant_id=actor.session.tenant_id,
        connection_id=thread.connection_id,
        conversation_id=thread.id,
        direction="outbound",
        kind=data.kind,
        body=body,
        payload=payload,
        callback_token=callback,
        client_key=key,
        request_hash=fingerprint,
        sender_id=actor.user.id,
        status="queued",
    )
    db.add(message)
    thread.last_message_at = now()
    thread.last_message_body = body[:200] if body else None
    await db.flush()
    record(
        db,
        "whatsapp.message_queued",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=ip,
        details={
            "message_id": message.id,
            "conversation_id": thread.id,
            "opt_in_confirmed": data.optInConfirmed,
        },
    )
    return message_out(message)


async def assign_conversation(
    db: AsyncSession, actor: Actor, conversation_id: int, user_id: int | None
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    if user_id is not None:
        # Only an active member of this company, and only someone the assigner may give work to.
        from janus_api.crm.activities import check_assignable

        await check_assignable(
            db, actor.session.tenant_id, actor.user.id, actor.permissions, user_id
        )
    thread.assigned_user_id = user_id
    await db.flush()
    record(
        db,
        "whatsapp.conversation_assigned",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        details={"conversation_id": thread.id, "assigned_to": user_id},
    )
    return (await conversations(db, actor, conversation_id=conversation_id))[0]


async def update_status(
    db: AsyncSession, actor: Actor, conversation_id: int, status: str
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    thread.status = status
    await db.flush()
    record(
        db,
        "whatsapp.conversation_status",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        details={"conversation_id": thread.id, "status": status},
    )
    return (await conversations(db, actor, conversation_id=conversation_id))[0]


async def update_priority(
    db: AsyncSession, actor: Actor, conversation_id: int, priority: str
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    thread.priority = priority
    await db.flush()
    return (await conversations(db, actor, conversation_id=conversation_id))[0]


async def mark_read(
    db: AsyncSession, actor: Actor, conversation_id: int
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    thread.unread_count = 0
    await db.flush()
    return (await conversations(db, actor, conversation_id=conversation_id))[0]


async def list_notes(db: AsyncSession, actor: Actor, conversation_id: int) -> list[schemas.NoteOut]:
    await get_conversation(db, actor, conversation_id)
    rows = (
        await db.execute(
            select(ConversationNote, User.name.label("user_name"))
            .outerjoin(User, User.id == ConversationNote.user_id)
            .where(ConversationNote.conversation_id == conversation_id)
            .order_by(ConversationNote.id.desc())
        )
    ).all()
    return [
        schemas.NoteOut(
            id=str(n.id),
            userId=str(n.user_id),
            userName=user_name or "",
            body=n.body,
            createdAt=n.created_at,
        )
        for n, user_name in rows
    ]


async def add_note(
    db: AsyncSession, actor: Actor, conversation_id: int, body: str
) -> schemas.NoteOut:
    await get_conversation(db, actor, conversation_id)
    note = ConversationNote(
        tenant_id=actor.session.tenant_id,
        conversation_id=conversation_id,
        user_id=actor.user.id,
        body=body,
    )
    db.add(note)
    await db.flush()
    return schemas.NoteOut(
        id=str(note.id),
        userId=str(actor.user.id),
        userName=actor.user.name,
        body=note.body,
        createdAt=note.created_at,
    )


async def list_tags(db: AsyncSession, tenant_id: int) -> list[schemas.TagOut]:
    rows = (
        await db.scalars(
            select(ConversationTag)
            .where(ConversationTag.tenant_id == tenant_id)
            .order_by(ConversationTag.name)
        )
    ).all()
    return [schemas.TagOut(id=str(t.id), name=t.name, color=t.color) for t in rows]


async def add_tag(
    db: AsyncSession, actor: Actor, conversation_id: int, name: str, color: str
) -> schemas.ConversationOut:
    await get_conversation(db, actor, conversation_id)
    tenant_id = actor.session.tenant_id
    tag = await db.scalar(
        select(ConversationTag).where(
            ConversationTag.tenant_id == tenant_id, ConversationTag.name == name
        )
    )
    if tag is None:
        tag = ConversationTag(tenant_id=tenant_id, name=name, color=color)
        db.add(tag)
        await db.flush()
    await db.execute(
        insert(ConversationTagLink)
        .values(tenant_id=tenant_id, conversation_id=conversation_id, tag_id=tag.id)
        .on_conflict_do_nothing(index_elements=["conversation_id", "tag_id"])
    )
    await db.flush()
    return (await conversations(db, actor, conversation_id=conversation_id))[0]


async def remove_tag(
    db: AsyncSession, actor: Actor, conversation_id: int, tag_id: int
) -> schemas.ConversationOut:
    await get_conversation(db, actor, conversation_id)
    await db.execute(
        delete(ConversationTagLink).where(
            ConversationTagLink.conversation_id == conversation_id,
            ConversationTagLink.tag_id == tag_id,
        )
    )
    await db.flush()
    return (await conversations(db, actor, conversation_id=conversation_id))[0]


async def list_quick_replies(db: AsyncSession, actor: Actor) -> list[schemas.QuickReplyOut]:
    rows = (
        await db.scalars(
            select(QuickReply)
            .where(
                QuickReply.tenant_id == actor.session.tenant_id,
                or_(QuickReply.user_id == actor.user.id, QuickReply.shared.is_(True)),
            )
            .order_by(QuickReply.title)
        )
    ).all()
    return [
        schemas.QuickReplyOut(
            id=str(r.id), title=r.title, body=r.body, shared=r.shared, createdAt=r.created_at
        )
        for r in rows
    ]


async def create_quick_reply(
    db: AsyncSession, actor: Actor, data: schemas.QuickReplyInput
) -> schemas.QuickReplyOut:
    row = QuickReply(
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        title=data.title,
        body=data.body,
        shared=data.shared,
    )
    db.add(row)
    await db.flush()
    return schemas.QuickReplyOut(
        id=str(row.id), title=row.title, body=row.body, shared=row.shared, createdAt=row.created_at
    )


async def update_quick_reply(
    db: AsyncSession, actor: Actor, reply_id: int, data: schemas.QuickReplyInput
) -> schemas.QuickReplyOut:
    row = await db.get(QuickReply, reply_id)
    if row is None or row.tenant_id != actor.session.tenant_id:
        raise ApiError("not_found", "Quick reply not found.", 404)
    if row.user_id != actor.user.id:
        raise ApiError("forbidden", "You can only edit your own quick replies.", 403)
    row.title = data.title
    row.body = data.body
    row.shared = data.shared
    await db.flush()
    return schemas.QuickReplyOut(
        id=str(row.id), title=row.title, body=row.body, shared=row.shared, createdAt=row.created_at
    )


async def delete_quick_reply(db: AsyncSession, actor: Actor, reply_id: int) -> None:
    row = await db.get(QuickReply, reply_id)
    if row is None or row.tenant_id != actor.session.tenant_id:
        raise ApiError("not_found", "Quick reply not found.", 404)
    if row.user_id != actor.user.id:
        raise ApiError("forbidden", "You can only delete your own quick replies.", 403)
    await db.delete(row)
    await db.flush()
