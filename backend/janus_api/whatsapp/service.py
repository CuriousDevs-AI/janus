import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.fernet import InvalidToken
from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, delete, false, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core import blobstore, paging
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.money import inr_exact, rupees_to_paise
from janus_api.core.phones import phone_like
from janus_api.core.security import cipher, digest, now, random_token
from janus_api.core.tenancy import current_tenant
from janus_api.crm import field_security
from janus_api.crm.crm_access import crm_scope
from janus_api.crm.models import Contact, CrmWorkspace, Deal, Lead
from janus_api.crm.service import get_contact
from janus_api.org.models import Membership
from janus_api.org.service import active_member, lock_workspace
from janus_api.plugins.providers import meta_chat
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp import identity, meta, phone_app, providers, routing, schemas
from janus_api.whatsapp.models import (
    ChatAgentStatus,
    ChatEvent,
    ChatMedia,
    Conversation,
    ConversationMember,
    ConversationTag,
    ConversationTagLink,
    Message,
    QuickReply,
    WhatsAppConnection,
)


async def hidden_from(db: AsyncSession, actor: Actor) -> frozenset[str]:
    """The fields this person's role hides (crm/field_security): the inbox reads a chat's customer
    as their CRM screens read the lead."""
    return (await field_security.policy_for(db, actor)).hidden


def as_read[Out: BaseModel](out: Out, hidden: frozenset[str]) -> Out:
    """`out` as someone with `hidden` fields reads it: the values that carry one gone (a chat's
    phone or email, its lead's owner) and their figures out of every text in it."""
    if not hidden:
        return out
    return type(out).model_validate(field_security.redact_all(out.model_dump(), hidden))


def decrypt(value: str) -> str:
    try:
        return cipher().decrypt(value.encode()).decode()
    except InvalidToken as error:
        raise ApiError(
            "encryption_unavailable", "WhatsApp credentials could not be decrypted.", 503
        ) from error


async def all_numbers(db: AsyncSession) -> list[WhatsAppConnection]:
    """The company's numbers, default first. Filtered to the request's company explicitly, not
    only by RLS, so a role that bypasses RLS still cannot see another company's numbers."""
    return list(
        (
            await db.scalars(
                select(WhatsAppConnection)
                .where(WhatsAppConnection.tenant_id == current_tenant())
                .order_by(WhatsAppConnection.is_default.desc(), WhatsAppConnection.id)
            )
        ).all()
    )


async def number(db: AsyncSession, number_id: int | None = None) -> WhatsAppConnection:
    """One number by its id, or the company's default number."""
    query = select(WhatsAppConnection).where(WhatsAppConnection.tenant_id == current_tenant())
    if number_id is not None:
        query = query.where(WhatsAppConnection.connection_id == number_id)
    else:
        query = query.order_by(WhatsAppConnection.is_default.desc(), WhatsAppConnection.id)
    row = await db.scalar(query.limit(1))
    if row is None:
        raise ApiError(
            "whatsapp_not_connected" if number_id is None else "not_found",
            "Connect WhatsApp Business in Lead Sources first."
            if number_id is None
            else "WhatsApp number not found.",
            404,
        )
    return row


async def managed_number(
    db: AsyncSession, actor: Actor, number_id: int | None, *, change: bool = True
) -> WhatsAppConnection:
    """A number to manage, found as Plugins finds its account (`get_plugin`): outside the
    person's CRM workspaces it is not found, and with `change` one whose chats are filed in a
    workspace they are not in is refused."""
    from janus_api.plugins.service import get_plugin

    row = await number(db, number_id)
    if row.plugin_connection_id is not None:
        await get_plugin(db, actor, row.plugin_connection_id, change=change)
    return row


async def connection(db: AsyncSession) -> WhatsAppConnection:
    return await number(db)


async def thread_number(db: AsyncSession, thread: Conversation) -> WhatsAppConnection:
    return await number(db, thread.connection_id)


async def connection_out(
    db: AsyncSession, row: WhatsAppConnection, token: str | None = None
) -> schemas.ConnectionOut:
    from janus_api.plugins.models import PluginConnection

    source = await db.get(SourceConnection, row.connection_id)
    assert source is not None
    plugin = (
        await db.get(PluginConnection, row.plugin_connection_id)
        if row.plugin_connection_id is not None
        else None
    )
    sync = row.phone_sync or {}
    past = sync.get("history")
    if past in ("due", "unsure"):
        past = "asking"
    elif past == "asked":
        past = "importing"
    return schemas.ConnectionOut(
        id=str(source.id),
        label=row.label,
        channel=row.channel,
        provider=row.provider,
        providerLabel=providers.LABELS.get(row.provider, row.provider),
        isDefault=row.is_default,
        capabilities=sorted(providers.capabilities(row.provider)),
        routingStatus=row.routing_status,
        qualityRating=row.quality_rating,
        messagingLimit=row.messaging_limit,
        healthCheckedAt=row.health_checked_at,
        wabaId=row.waba_id,
        phoneNumberId=row.phone_number_id,
        displayPhone=row.display_phone,
        verifiedName=row.verified_name,
        status=source.status,
        callbackUrl=f"{str(get_settings().public_api_url).rstrip('/')}/v1/ingest/whatsapp/{source.public_key}",
        webhookVerifiedAt=row.webhook_verified_at,
        verifyToken=token,
        attention=(
            plugin.last_error or ""
            if plugin is not None
            and plugin.status == "needs_attention"
            and row.webhook_verified_at is not None
            else ""
        ),
        pastChats=past,
        pastChatsProgress=sync.get("progress") if past == "importing" else None,
    )


async def link_plugin(
    db: AsyncSession, row: WhatsAppConnection, source: SourceConnection, user_id: int
) -> None:
    """Every number and inbox is a plugin account (Business Management → Plugins) whose route
    holds its CRM; a number set up again keeps its account."""
    from janus_api.plugins.service import adopt_number, sync_number

    if row.plugin_connection_id is None:
        await adopt_number(db, row, source, user_id)
    else:
        await sync_number(db, row)
    await db.flush()


async def configure(
    db: AsyncSession, actor: Actor, data: schemas.ConnectionInput, ip: str
) -> schemas.ConnectionOut:
    from janus_api.plugins.service import check_number

    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    await check_number(db, actor, data.phoneNumberId)
    row = await db.scalar(
        select(WhatsAppConnection).where(WhatsAppConnection.phone_number_id == data.phoneNumberId)
    )
    if row is not None and (row.waba_id != data.wabaId or row.provider != "meta"):
        raise ApiError(
            "number_in_use",
            "This number is already connected another way. Disconnect it there first.",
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
            provider="meta",
            is_default=not await db.scalar(
                select(WhatsAppConnection.id).where(WhatsAppConnection.is_default.is_(True))
            ),
        )
        db.add(row)
    if data.label is not None:
        row.label = data.label.strip()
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
    await link_plugin(db, row, source, actor.user.id)
    record(
        db,
        "whatsapp.configured",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": source.id},
    )
    return await connection_out(db, row, verify_token)


async def ensure_ready(
    db: AsyncSession, row: WhatsAppConnection | None = None
) -> WhatsAppConnection:
    row = row or await connection(db)
    status = await db.scalar(
        select(SourceConnection.status).where(SourceConnection.id == row.connection_id)
    )
    if status != "connected" and row.webhook_verified_at and row.channel == "whatsapp":
        raise ApiError(
            "whatsapp_not_ready",
            "This WhatsApp number is not working in Janus right now. Business Management → "
            "Plugins says what to do.",
            409,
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
    db: AsyncSession, actor: Actor, contact_id: int, number_id: int | None = None
) -> schemas.ConversationOut:
    contact = await get_contact(
        db, actor.session.tenant_id, actor.user.id, actor.permissions, contact_id
    )
    if number_id is None and contact.phone:
        # Without a choice: the default WhatsApp number when the customer has a phone.
        whatsapp = [n for n in await all_numbers(db) if n.channel == "whatsapp"]
        number_id = whatsapp[0].connection_id if whatsapp else None
    row = await ensure_ready(db, await number(db, number_id))
    if row.channel in meta_chat.CHANNELS:
        existing = await db.scalar(
            select(Conversation.id).where(
                Conversation.connection_id == row.connection_id,
                Conversation.contact_id == contact_id,
                Conversation.external_id.is_not(None),
            )
        )
        if existing is None:
            raise ApiError(
                "meta_customer_first",
                f"{meta_chat.NAMES[row.channel]} chats start when the customer writes to you.",
                422,
            )
        return (await conversations(db, actor, conversation_id=existing))[0]
    if row.channel == "email" and not contact.email:
        raise ApiError("email_required", "This customer needs an email address first.", 422)
    written = await db.scalar(
        select(Conversation.id).where(
            Conversation.connection_id == row.connection_id,
            Conversation.contact_id == contact_id,
            Conversation.external_id.is_not(None),
        )
    )
    if row.channel != "email" and not contact.phone and written is None:
        raise ApiError(
            "phone_required", "This customer needs a phone number before using WhatsApp.", 422
        )
    thread = await get_or_create_conversation(
        db, actor.session.tenant_id, row.connection_id, contact_id
    )
    if thread.lead_id is None:
        lead = await db.scalar(
            select(Lead)
            .where(Lead.tenant_id == actor.session.tenant_id, Lead.contact_id == contact_id)
            .order_by(Lead.stage.in_(routing.CLOSED_STAGES), Lead.id.desc())
            .limit(1)
        )
        if lead is not None:
            thread.lead_id, thread.crm_id = lead.id, lead.crm_id
            await db.flush()
    return (await conversations(db, actor, conversation_id=thread.id))[0]


async def visibility(db: AsyncSession, actor: Actor) -> ColumnElement[bool] | None:
    """Who sees a chat: its assignee, its collaborators, anyone who may see its lead (the same CRM
    scope as every CRM screen, workspace included), and, while nobody has it, the workspace's
    people (the shared queue). None means everything (company-wide readers)."""
    tenant_id, me = actor.session.tenant_id, actor.user.id
    scope = await crm_scope(db, tenant_id, me, actor.permissions)
    if scope.owners is None and scope.crm_ids is None:
        return None
    lead_visible = select(Lead.id).where(Lead.id == Conversation.lead_id, *scope.leads())
    older = select(Lead.id).where(Lead.contact_id == Conversation.contact_id, *scope.leads())
    member = select(ConversationMember.id).where(
        ConversationMember.conversation_id == Conversation.id, ConversationMember.user_id == me
    )
    return or_(
        Conversation.assigned_user_id == me,
        member.exists(),
        and_(Conversation.assigned_user_id.is_(None), *scope.workspace(Conversation.crm_id)),
        lead_visible.exists(),
        and_(Conversation.lead_id.is_(None), older.exists()),
    )


# A chat whose messages moved to another on the same number when its customer was merged
# (crm/duplicates.py) is empty and closed: kept for the reports, never listed.
_NOT_JOINED = or_(
    Conversation.closed_reason.is_distinct_from("duplicate"),
    Conversation.last_message_body.is_not(None),
)


def _view(view: str, me: int) -> list[ColumnElement[bool]]:
    member = select(ConversationMember.id).where(
        ConversationMember.conversation_id == Conversation.id, ConversationMember.user_id == me
    )
    mentioned = select(Message.id).where(
        Message.conversation_id == Conversation.id,
        Message.direction == "note",
        Message.payload["mentions"].contains([me]),
    )
    active = Conversation.status.in_(("open", "pending"))
    views: dict[str, list[ColumnElement[bool]]] = {
        "mine": [Conversation.assigned_user_id == me, active],
        "unassigned": [Conversation.assigned_user_id.is_(None), active],
        "collaborating": [member.exists(), Conversation.status != "closed"],
        "mentions": [mentioned.exists()],
        "snoozed": [Conversation.status == "snoozed"],
        "closed": [Conversation.status == "closed"],
        "all": [Conversation.status != "closed"],
        "overdue": [
            active,
            Conversation.sla_due_at.is_not(None),
            Conversation.sla_due_at <= func.now(),
        ],
    }
    return views[view]


VIEWS = ("overdue", "mine", "unassigned", "collaborating", "mentions", "snoozed", "closed", "all")


async def view_counts(db: AsyncSession, actor: Actor) -> schemas.ViewCounts:
    """How many chats each view holds, counted by the database over everything visible."""
    seen = await visibility(db, actor)
    columns = [
        func.count(Conversation.id).filter(and_(*_view(v, actor.user.id))).label(v) for v in VIEWS
    ]
    query = select(*columns).where(Conversation.tenant_id == actor.session.tenant_id, _NOT_JOINED)
    if seen is not None:
        query = query.where(seen)
    row = (await db.execute(query)).one()
    return schemas.ViewCounts(**{v: int(getattr(row, v) or 0) for v in VIEWS})


async def conversations(
    db: AsyncSession,
    actor: Actor,
    *,
    before_id: int = 0,
    limit: int = 50,
    conversation_id: int | None = None,
    contact_id: int | None = None,
    view: str | None = None,
    q: str = "",
    crm_id: int | None = None,
    number_id: int | None = None,
) -> list[schemas.ConversationOut]:
    seen = await visibility(db, actor)
    policy = await field_security.policy_for(db, actor)
    chat_lead = (
        select(Lead.id)
        .where(
            Lead.contact_id == Conversation.contact_id, Lead.tenant_id == actor.session.tenant_id
        )
        .order_by(Lead.id.desc())
        .limit(1)
        .correlate(Conversation)
        .scalar_subquery()
    )
    the_lead = func.coalesce(Conversation.lead_id, chat_lead)
    ChatLead = aliased(Lead, name="chat_lead")
    LeadOwner = aliased(User, name="lead_owner")
    AssignedUser = aliased(User, name="assigned_user")
    query = (
        select(
            Conversation,
            Contact,
            ChatLead.owner_id.label("lead_owner_id"),
            ChatLead.id.label("lead_id"),
            ChatLead.stage.label("lead_stage"),
            LeadOwner.name.label("owner_name"),
            AssignedUser.name.label("assigned_user_name"),
            CrmWorkspace.name.label("crm_name"),
        )
        .join(Contact, Contact.id == Conversation.contact_id)
        .outerjoin(ChatLead, ChatLead.id == the_lead)
        .outerjoin(LeadOwner, LeadOwner.id == ChatLead.owner_id)
        .outerjoin(AssignedUser, AssignedUser.id == Conversation.assigned_user_id)
        .outerjoin(CrmWorkspace, CrmWorkspace.id == Conversation.crm_id)
        .where(Conversation.tenant_id == actor.session.tenant_id, _NOT_JOINED)
    )
    if seen is not None:
        query = query.where(seen)
    if conversation_id is not None:
        query = query.where(Conversation.id == conversation_id)
    if contact_id is not None:
        query = query.where(Conversation.contact_id == contact_id)
    if view is not None:
        query = query.where(*_view(view, actor.user.id))
    if crm_id is not None:
        query = query.where(Conversation.crm_id == crm_id)
    if number_id is not None:
        query = query.where(Conversation.connection_id == number_id)
    if q.strip():
        typed = q.strip().replace("%", "").replace("_", "")
        term = f"%{typed}%"
        # Never found by a value hidden from the asker, as the CRM lists search.
        with field_security.use(policy):
            query = query.where(
                or_(
                    field_security.text_like(Contact.name, term),
                    Contact.phone_e164.ilike(phone_like(typed))
                    if field_security.searchable("phone")
                    else false(),
                    field_security.text_like(Contact.company, term),
                )
            )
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
    members_by_conv = await _members(db, conv_ids)
    accounts = {n.connection_id: n for n in await all_numbers(db)}
    chats = [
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
            extendedWindowEndsAt=meta_chat.window(
                accounts[c.connection_id].channel, c.last_inbound_at
            )[1]
            if c.connection_id in accounts
            else None,
            tags=tags_by_conv.get(c.id, []),
            leadId=str(lead_id) if lead_id else None,
            leadStage=lead_stage,
            crmId=str(c.crm_id) if c.crm_id else None,
            crmName=crm_name,
            snoozedUntil=c.snoozed_until,
            closedReason=c.closed_reason,
            optedOut=c.opted_out_at is not None,
            assignedAt=c.assigned_at,
            awaitingSince=c.awaiting_since,
            slaDueAt=c.sla_due_at,
            numberId=str(c.connection_id),
            numberLabel=(
                accounts[c.connection_id].label or accounts[c.connection_id].display_phone
                if c.connection_id in accounts
                else None
            ),
            channel=accounts[c.connection_id].channel
            if c.connection_id in accounts
            else "whatsapp",
            email=p.email,
            # A username reaches the customer as their number does: hidden with it.
            username=c.username if "phone" not in policy.hidden else None,
            numberNotShared=p.phone_e164 is None and identity.user_id(c.external_id) is not None,
            canAskNumber=identity.can_ask(accounts.get(c.connection_id), c, p),
            subject=c.subject,
            members=members_by_conv.get(c.id, []),
        )
        for (
            c,
            p,
            lead_owner_id,
            lead_id,
            lead_stage,
            owner_name,
            assigned_user_name,
            crm_name,
        ) in rows
    ]
    return [as_read(chat, policy.hidden) for chat in chats]


async def _members(db: AsyncSession, conv_ids: list[int]) -> dict[int, list[schemas.MemberOut]]:
    if not conv_ids:
        return {}
    rows = (
        await db.execute(
            select(ConversationMember, User.name)
            .join(User, User.id == ConversationMember.user_id)
            .where(ConversationMember.conversation_id.in_(conv_ids))
            .order_by(ConversationMember.id)
        )
    ).all()
    out: dict[int, list[schemas.MemberOut]] = {}
    for m, name in rows:
        out.setdefault(m.conversation_id, []).append(
            schemas.MemberOut(
                userId=str(m.user_id),
                name=name,
                addedBy=str(m.added_by) if m.added_by else None,
                createdAt=m.created_at,
            )
        )
    return out


async def one(db: AsyncSession, actor: Actor, conversation_id: int) -> schemas.ConversationOut:
    rows = await conversations(db, actor, conversation_id=conversation_id)
    if not rows:
        raise ApiError("not_found", "Conversation not found.", 404)
    return rows[0]


async def get_conversation(db: AsyncSession, actor: Actor, conversation_id: int) -> Conversation:
    if not await conversations(db, actor, conversation_id=conversation_id):
        raise ApiError("not_found", "Conversation not found.", 404)
    row = await db.get(Conversation, conversation_id)
    assert row is not None
    return row


async def visible_ids(db: AsyncSession, actor: Actor, ids: list[int]) -> set[int]:
    """Which of these chats this person may see (for the live feed)."""
    if not ids:
        return set()
    seen = await visibility(db, actor)
    query = select(Conversation.id).where(
        Conversation.tenant_id == actor.session.tenant_id, Conversation.id.in_(ids)
    )
    if seen is not None:
        query = query.where(seen)
    return set((await db.scalars(query)).all())


def message_out(
    row: Message,
    sender_name: str | None = None,
    media: ChatMedia | None = None,
    quoted: Message | None = None,
) -> schemas.MessageOut:
    mentions = row.payload.get("mentions") if row.direction == "note" else None
    return schemas.MessageOut(
        media=media_out(media) if media else None,
        replyTo=schemas.QuotedOut(
            id=str(quoted.id), direction=quoted.direction, body=quoted.body[:300], kind=quoted.kind
        )
        if quoted
        else None,
        reactions=dict(row.reactions or {}),
        source=row.source,
        subject=row.subject,
        automation=str(row.payload.get("workflow_name"))
        if row.payload.get("workflow_name")
        else None,
        id=str(row.id),
        direction=row.direction,
        kind=row.kind,
        body=row.body,
        status=row.status,
        errorCode=row.error_code,
        createdAt=row.created_at,
        senderId=str(row.sender_id) if row.sender_id else None,
        senderName=sender_name,
        event=str(row.payload.get("event")) if row.direction == "system" else None,
        mentions=[str(m) for m in mentions] if isinstance(mentions, list) else [],
    )


async def messages(
    db: AsyncSession, actor: Actor, conversation_id: int, before_id: int, limit: int
) -> list[schemas.MessageOut]:
    """The whole timeline: the customer's and the team's messages, notes and system events."""
    await get_conversation(db, actor, conversation_id)
    query = (
        select(Message, User.name)
        .outerjoin(User, User.id == Message.sender_id)
        .where(Message.conversation_id == conversation_id)
    )
    if before_id:
        query = query.where(Message.id < before_id)
    rows = (await db.execute(query.order_by(Message.id.desc()).limit(limit))).all()
    hidden = await hidden_from(db, actor)
    media_ids = [r.media_id for r, _ in rows if r.media_id]
    quote_ids = [r.reply_to_id for r, _ in rows if r.reply_to_id]
    media = (
        {m.id: m for m in (await db.scalars(select(ChatMedia).where(ChatMedia.id.in_(media_ids))))}
        if media_ids
        else {}
    )
    quotes = (
        {q.id: q for q in (await db.scalars(select(Message).where(Message.id.in_(quote_ids))))}
        if quote_ids
        else {}
    )
    return [
        as_read(
            message_out(
                row,
                name,
                media.get(row.media_id) if row.media_id else None,
                quotes.get(row.reply_to_id) if row.reply_to_id else None,
            ),
            hidden,
        )
        for row, name in reversed(rows)
    ]


def refuse_hidden_markers(data: schemas.SendMessage, hidden: frozenset[str]) -> None:
    """A message carrying what a field hidden from its sender reads as ("(phone hidden)": a
    suggested reply written from the chat as they read it) is refused (422) before it is sent:
    the customer would get the markers in place of the figures."""
    texts = [("body", "Message", data.body), ("subject", "Subject", data.subject)]
    texts += [("parameters", "Template value", value) for value in data.parameters]
    for name, label, typed in texts:
        if field_security.as_shown(typed, hidden):
            raise field_security.hidden_text_refused(name, label, new=True)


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
    refuse_hidden_markers(data, await hidden_from(db, actor))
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
    row = await ensure_ready(db, await thread_number(db, thread))
    needed = "templates" if data.kind == "template" else "media" if data.mediaId else "session"
    if needed not in providers.capabilities(row.provider):
        raise ApiError(
            "provider_unsupported",
            f"{providers.LABELS.get(row.provider, row.provider)} does not let Janus send this; "
            "reply from the provider's own inbox.",
            422,
        )
    contact = await db.get(Contact, thread.contact_id)
    assert contact is not None
    if row.channel == "email":
        payload = await email_payload(db, row, thread, contact, data)
        body = data.body.strip()
    elif row.channel in meta_chat.CHANNELS:
        if contact.do_not_contact:
            raise ApiError(
                "do_not_contact", "This customer is suppressed from outbound communication.", 409
            )
        body = data.body.strip()
        # A reply inside Meta's window (24 hours; 7 days by a person with Human Agent).
        payload = meta_chat.build_payload(
            row.channel, thread.external_id, thread.last_inbound_at, data.kind, body
        )
    else:
        reach = identity.recipient(row, thread, contact)
        if contact.do_not_contact:
            raise ApiError(
                "do_not_contact",
                "This customer is suppressed from outbound communication.",
                409,
            )
        if thread.opted_out_at is not None:
            raise ApiError(
                "opted_out",
                "This customer sent STOP. They can be messaged again after they write START.",
                409,
            )
        if data.kind == "template":
            from janus_api.privacy.consent import withdrawn

            if await withdrawn(db, contact.tenant_id, contact.id, "whatsapp"):
                raise ApiError(
                    "consent_withdrawn",
                    "This customer withdrew consent for WhatsApp messages. A template cannot be "
                    "sent until they agree again.",
                    409,
                )
        if data.kind == "template" and not contact.whatsapp_opt_in:
            raise ApiError(
                "whatsapp_opt_in_required",
                "Record WhatsApp opt-in before sending a template message.",
                409,
            )
        body = data.body.strip()
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            **reach,
            "type": data.kind,
        }
        if data.kind == "text":
            _require_window(thread)
            payload["text"] = {"body": body, "preview_url": False}
        elif data.kind == "contact_request":
            _require_window(thread)
            if not identity.can_ask(row, thread, contact):
                raise ApiError(
                    "number_known", "Only a customer who has not shared their number is asked.", 409
                )
            payload["type"] = "interactive"
            payload["interactive"] = {
                "type": "request_contact_info",
                "body": {"text": body},
                "action": {"name": "request_contact_info"},
            }
        elif data.kind in schemas.MEDIA_KINDS:
            _require_window(thread)
            media = await db.get(ChatMedia, int(data.mediaId or 0))
            if (
                media is None
                or media.conversation_id != thread.id
                or media.direction != "outbound"
                or media.status != "stored"
            ):
                raise ApiError("media_not_found", "Upload the file to this chat first.", 422)
            if media_kind(media.mime_type) != data.kind:
                raise ApiError("media_kind_mismatch", "This file cannot be sent as that type.", 422)
            part: dict[str, object] = {"id": None}  # The worker uploads the file to Meta.
            if body and data.kind != "audio":
                part["caption"] = body
            if data.kind == "document":
                part["filename"] = media.filename or "document"
            payload[data.kind] = part
        else:
            if "templates" not in providers.capabilities(row.provider):
                raise ApiError("provider_unsupported", "This number cannot send templates.", 422)
            options = await providers.get(row.provider).templates(
                providers.account_for(row), name=data.templateName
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
                                "parameters": [
                                    {"type": "text", "text": p} for p in data.parameters
                                ],
                            }
                        ]
                    }
                    if data.parameters
                    else {}
                ),
            }
    reply_to = None
    if data.replyToId:
        reply_to = await db.scalar(
            select(Message).where(
                Message.id == int(data.replyToId), Message.conversation_id == thread.id
            )
        )
        if reply_to is None or not reply_to.provider_id:
            raise ApiError("reply_target_invalid", "That message cannot be replied to.", 422)
        if row.channel == "email":
            payload["in_reply_to"] = reply_to.provider_id
        else:
            payload["context"] = {"message_id": reply_to.provider_id}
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
        media_id=int(data.mediaId) if data.mediaId else None,
        reply_to_id=reply_to.id if reply_to else None,
        subject=str(payload.get("subject") or "")[:500] or None,
    )
    db.add(message)
    thread.last_message_at = now()
    thread.last_message_body = (
        ingest_preview(data.kind, body)
        if data.kind in schemas.MEDIA_KINDS
        else (body or str(payload.get("subject") or ""))[:200] or None
    )
    routing.answered(thread, now())
    await db.flush()
    # Replying makes the chat yours if nobody had it, and brings a closed chat back.
    if thread.status in ("closed", "snoozed"):
        _reopen(thread)
        routing.system_event(
            db,
            thread,
            f"{actor.user.name} reopened this chat by replying",
            "reopened",
            actor.user.id,
        )
    if thread.assigned_user_id is None:
        lead = await db.get(Lead, thread.lead_id) if thread.lead_id else None
        await routing.assign(db, thread, actor.user.id, "replied", lead=lead)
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


async def email_payload(
    db: AsyncSession,
    row: WhatsAppConnection,
    thread: Conversation,
    contact: Contact,
    data: schemas.SendMessage,
) -> dict[str, object]:
    """An email reply: our own Message-ID, the subject carried on ("Re: …"), and In-Reply-To /
    References to the customer's latest mail so it threads in their mail app."""
    if data.kind != "email":
        raise ApiError("email_kind_required", "This chat is email: write an email.", 422)
    if not contact.email:
        raise ApiError("email_required", "This customer has no email address.", 422)
    if contact.do_not_contact:
        raise ApiError(
            "do_not_contact", "This customer is suppressed from outbound communication.", 409
        )
    last = await db.scalar(
        select(Message)
        .where(
            Message.conversation_id == thread.id,
            Message.direction == "inbound",
            Message.kind == "email",
            Message.provider_id.is_not(None),
            ~Message.provider_id.contains("#"),
        )
        .order_by(Message.id.desc())
        .limit(1)
    )
    subject = data.subject.strip()
    if not subject and thread.subject:
        subject = (
            thread.subject if thread.subject.lower().startswith("re:") else f"Re: {thread.subject}"
        )
    if not subject:
        subject = f"Message from {row.verified_name or row.label or 'us'}"
    domain = (row.provider_config.get("from_address", "").rsplit("@", 1) + ["janus.local"])[1]
    payload: dict[str, object] = {
        "type": "email",
        "to": contact.email,
        "subject": subject[:500],
        "text": data.body.strip(),
        "message_id": f"<janus.{random_token()[:24]}@{domain}>",
    }
    if last is not None and last.provider_id:
        payload["in_reply_to"] = last.provider_id
        earlier = str(last.payload.get("references") or "")
        payload["references"] = f"{earlier} {last.provider_id}".strip()[-2000:]
    if data.mediaId:
        media = await db.get(ChatMedia, int(data.mediaId))
        if (
            media is None
            or media.conversation_id != thread.id
            or media.direction != "outbound"
            or media.status != "stored"
        ):
            raise ApiError("media_not_found", "Upload the file to this chat first.", 422)
    return payload


def _require_window(thread: Conversation) -> None:
    if thread.last_inbound_at is None or thread.last_inbound_at + timedelta(hours=24) <= now():
        raise ApiError(
            "template_required",
            "Use an approved template outside the 24-hour reply window.",
            422,
        )


def ingest_preview(kind: str, body: str) -> str | None:
    from janus_api.whatsapp.ingest import preview

    return preview(kind, body)


# What WhatsApp accepts per type (Cloud API media limits); documents capped at 16 MB here.
MEDIA_RULES: dict[str, tuple[set[str], int]] = {
    "image": ({"image/jpeg", "image/png"}, 5 * 1024 * 1024),
    "video": ({"video/mp4", "video/3gpp"}, 16 * 1024 * 1024),
    "audio": (
        {"audio/aac", "audio/mp4", "audio/mpeg", "audio/amr", "audio/ogg"},
        16 * 1024 * 1024,
    ),
    "document": (
        {
            "application/pdf",
            "text/plain",
            "text/csv",
            "application/msword",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.ms-excel",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/vnd.ms-powerpoint",
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        },
        16 * 1024 * 1024,
    ),
}


def media_kind(mime: str) -> str:
    base = mime.split(";")[0].strip().lower()
    for kind, (types, _) in MEDIA_RULES.items():
        if base in types:
            return kind
    if base == "image/webp":
        return "sticker"
    return "document"


def media_out(row: ChatMedia) -> schemas.MediaOut:
    return schemas.MediaOut(
        id=str(row.id),
        kind=media_kind(row.mime_type),
        mimeType=row.mime_type,
        filename=row.filename,
        sizeBytes=row.size_bytes,
        status=row.status,
        errorCode=row.error_code,
    )


async def upload_media(
    db: AsyncSession, actor: Actor, conversation_id: int, data: bytes, mime: str, filename: str
) -> schemas.MediaOut:
    """Keeps a file the agent is about to send. It goes to Meta when the message is sent."""
    thread = await get_conversation(db, actor, conversation_id)
    base = mime.split(";")[0].strip().lower()
    kind = next((k for k, (types, _) in MEDIA_RULES.items() if base in types), None)
    if kind is None:
        raise ApiError(
            "media_type_unsupported",
            "WhatsApp accepts JPG/PNG photos, MP4 videos, audio, PDFs and Office files.",
            422,
        )
    limit = MEDIA_RULES[kind][1]
    if not data:
        raise ApiError("media_empty", "The file is empty.", 422)
    if len(data) > limit:
        raise ApiError(
            "media_too_large", f"WhatsApp {kind} files can be up to {limit // 1048576} MB.", 422
        )
    clean = re.sub(r"[^A-Za-z0-9._ -]", "_", filename)[:200] or "file"
    row = ChatMedia(
        tenant_id=actor.session.tenant_id,
        conversation_id=thread.id,
        direction="outbound",
        mime_type=base,
        filename=clean,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        status="stored",
        uploaded_by=actor.user.id,
    )
    db.add(row)
    await db.flush()
    row.storage_key = f"chat/{row.tenant_id}/{thread.id}/{row.id}"
    await blobstore.put(row.storage_key, data)
    return media_out(row)


async def media_file(db: AsyncSession, actor: Actor, media_id: int) -> tuple[bytes, str, str]:
    row = await db.get(ChatMedia, media_id)
    if row is None or row.status != "stored" or not row.storage_key:
        raise ApiError("not_found", "File not found.", 404)
    await get_conversation(db, actor, row.conversation_id)
    return await blobstore.get(row.storage_key), row.mime_type, row.filename


async def react(
    db: AsyncSession, actor: Actor, conversation_id: int, message_id: int, emoji: str
) -> schemas.MessageOut:
    """The team's reaction to a customer message, sent to WhatsApp and shown on the message."""
    thread = await get_conversation(db, actor, conversation_id)
    account = await thread_number(db, thread)
    if "reactions" not in providers.capabilities(account.provider):
        raise ApiError("provider_unsupported", "Reactions are not possible on this chat.", 422)
    if thread.opted_out_at is not None:
        raise ApiError("opted_out", "This customer sent STOP.", 409)
    _require_window(thread)
    target = await db.scalar(
        select(Message)
        .where(Message.id == message_id, Message.conversation_id == thread.id)
        .with_for_update()
    )
    if target is None or not target.provider_id or target.direction not in ("inbound", "outbound"):
        raise ApiError("reply_target_invalid", "That message cannot be reacted to.", 422)
    contact = await db.get(Contact, thread.contact_id)
    assert contact is not None
    callback = random_token()
    db.add(
        Message(
            tenant_id=thread.tenant_id,
            connection_id=thread.connection_id,
            conversation_id=thread.id,
            direction="outbound",
            kind="reaction",
            body=emoji,
            payload={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                **identity.recipient(account, thread, contact),
                "type": "reaction",
                "reaction": {"message_id": target.provider_id, "emoji": emoji},
                "biz_opaque_callback_data": callback,
            },
            callback_token=callback,
            sender_id=actor.user.id,
            status="queued",
            reply_to_id=target.id,
        )
    )
    reactions = dict(target.reactions or {})
    if emoji:
        reactions["team"] = emoji
    else:
        reactions.pop("team", None)
    target.reactions = reactions
    await db.flush()
    return as_read(message_out(target), await hidden_from(db, actor))


async def retry(
    db: AsyncSession, actor: Actor, conversation_id: int, message_id: int
) -> schemas.MessageOut:
    """Sends a failed (or uncertain) message again as a new message. Uncertain ones are never
    resent by the system itself: only a person who checked may choose to."""
    thread = await get_conversation(db, actor, conversation_id)
    old = await db.scalar(
        select(Message).where(Message.id == message_id, Message.conversation_id == thread.id)
    )
    if old is None or old.direction != "outbound" or old.status not in ("failed", "unknown"):
        raise ApiError("not_retryable", "Only failed or uncertain messages can be sent again.", 409)
    if thread.opted_out_at is not None:
        raise ApiError("opted_out", "This customer sent STOP.", 409)
    if old.kind not in ("template", "email"):
        _require_window(thread)
    key = f"retry:{old.id}"
    existing = await db.scalar(
        select(Message).where(Message.conversation_id == thread.id, Message.client_key == key)
    )
    if existing is not None:
        return as_read(message_out(existing), await hidden_from(db, actor))
    callback = random_token()
    payload = dict(old.payload)
    payload["biz_opaque_callback_data"] = callback
    if old.media_id and isinstance(payload.get(old.kind), dict):
        payload[old.kind] = {**payload[old.kind], "id": None}  # type: ignore[dict-item]
    copy = Message(
        tenant_id=old.tenant_id,
        connection_id=old.connection_id,
        conversation_id=old.conversation_id,
        direction="outbound",
        kind=old.kind,
        body=old.body,
        payload=payload,
        callback_token=callback,
        client_key=key,
        request_hash=old.request_hash,
        sender_id=actor.user.id,
        status="queued",
        media_id=old.media_id,
        reply_to_id=old.reply_to_id,
    )
    db.add(copy)
    await db.flush()
    record(
        db,
        "whatsapp.message_retried",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        details={"message_id": copy.id, "retry_of": old.id},
    )
    return as_read(message_out(copy, actor.user.name), await hidden_from(db, actor))


async def signal_read(db: AsyncSession, actor: Actor, conversation_id: int, typing: bool) -> None:
    """Blue ticks for the customer's latest message, and optionally "typing…" (Meta shows it for
    up to 25 seconds or until we reply). Best effort, after the request."""
    thread = await get_conversation(db, actor, conversation_id)
    latest = await db.scalar(
        select(Message.provider_id)
        .where(Message.conversation_id == thread.id, Message.direction == "inbound")
        .order_by(Message.id.desc())
        .limit(1)
    )
    if not latest:
        return
    try:
        row = await ensure_ready(db, await thread_number(db, thread))
    except ApiError:
        return
    wanted = "typing" if typing else "read_receipts"
    if wanted not in providers.capabilities(row.provider):
        return
    if row.provider in ("meta", "meta_es") and not get_settings().meta_graph_version:
        return
    provider, account = providers.get(row.provider), providers.account_for(row)

    async def send() -> None:
        try:
            await provider.mark_read(account, latest, typing)
        except Exception:  # Read receipts are a courtesy; never fail the agent's action.
            return

    routing.spawn(send())


def _reopen(thread: Conversation) -> None:
    thread.status = "open"
    thread.snoozed_until = None
    thread.closed_reason = None
    thread.closed_at = None


async def assign_conversation(
    db: AsyncSession, actor: Actor, conversation_id: int, user_id: int | None
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    await db.refresh(thread, with_for_update=True)
    if user_id is not None:
        # Only an active member of this company, and only someone the assigner may give work to.
        from janus_api.crm.activities import check_assignable

        await check_assignable(
            db, actor.session.tenant_id, actor.user.id, actor.permissions, user_id
        )
    if user_id != thread.assigned_user_id:
        lead = await db.get(Lead, thread.lead_id) if thread.lead_id else None
        previous = thread.assigned_user_id
        await routing.assign(db, thread, user_id, "manual", actor_id=actor.user.id, lead=lead)
        # The person handing a chat over keeps following it as a collaborator.
        if previous is not None and user_id is not None and previous != user_id:
            await routing.add_member(db, thread, previous, actor.user.id)
        await db.execute(
            delete(ConversationMember).where(
                ConversationMember.conversation_id == thread.id,
                ConversationMember.user_id == user_id,
            )
        )
    await db.flush()
    record(
        db,
        "whatsapp.conversation_assigned",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        details={"conversation_id": thread.id, "assigned_to": user_id or 0},
    )
    return await one(db, actor, conversation_id)


CLOSE_WORDS = {
    "resolved": "resolved",
    "deal_won": "deal won",
    "deal_lost": "deal lost",
    "no_response": "no response",
    "spam": "spam",
    "duplicate": "duplicate",
    "other": "other",
}


async def update_status(
    db: AsyncSession, actor: Actor, conversation_id: int, data: schemas.StatusInput
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    await db.refresh(thread, with_for_update=True)
    status = "closed" if data.status == "resolved" else data.status
    reason = data.reason or ("resolved" if data.status == "resolved" else None)
    who = actor.user.name
    if status == "snoozed":
        until = data.snoozeUntil
        if until is None or until.tzinfo is None:
            raise ApiError("snooze_time_required", "Choose when the chat should come back.", 422)
        if not now() + timedelta(minutes=1) <= until <= now() + timedelta(days=90):
            raise ApiError("snooze_time_invalid", "Snooze for between a minute and 90 days.", 422)
        thread.status, thread.snoozed_until = "snoozed", until
        thread.closed_reason = thread.closed_at = None
        text = f"{who} snoozed this chat until {_ist(until)}"
    elif status == "closed":
        if reason is None:
            raise ApiError("close_reason_required", "Choose why the chat is closed.", 422)
        thread.status, thread.snoozed_until = "closed", None
        thread.closed_reason, thread.closed_at = reason, now()
        text = f"{who} closed this chat: {CLOSE_WORDS[reason]}"
        if data.note.strip():
            text += f" ({data.note.strip()})"
    else:
        was = thread.status
        thread.status, thread.snoozed_until = status, None
        thread.closed_reason = thread.closed_at = None
        if status == "open":
            text = (
                f"{who} reopened this chat"
                if was in ("closed", "snoozed")
                else f"{who} marked this open"
            )
        else:
            text = f"{who} marked this pending (waiting on the customer)"
    routing.system_event(db, thread, text, "status", actor.user.id, status=thread.status)
    await db.flush()
    if status == "closed":
        from janus_api.whatsapp.automation import fire

        await fire(db, thread, "chat_closed", reason=reason or "")
    record(
        db,
        "whatsapp.conversation_status",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        details={
            "conversation_id": thread.id,
            "status": thread.status,
            "reason": reason or "",
        },
    )
    return await one(db, actor, conversation_id)


def _ist(moment: datetime) -> str:
    local = moment.astimezone(timezone(timedelta(hours=5, minutes=30)))
    return local.strftime("%-d %b, %-I:%M %p")


async def update_priority(
    db: AsyncSession, actor: Actor, conversation_id: int, priority: str
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    thread.priority = priority
    await db.flush()
    return await one(db, actor, conversation_id)


async def mark_read(
    db: AsyncSession, actor: Actor, conversation_id: int
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    if thread.unread_count:
        thread.unread_count = 0
        await db.flush()
        await signal_read(db, actor, conversation_id, typing=False)
    return await one(db, actor, conversation_id)


async def list_notes(db: AsyncSession, actor: Actor, conversation_id: int) -> list[schemas.NoteOut]:
    await get_conversation(db, actor, conversation_id)
    rows = (
        await db.execute(
            select(Message, User.name.label("user_name"))
            .outerjoin(User, User.id == Message.sender_id)
            .where(Message.conversation_id == conversation_id, Message.direction == "note")
            .order_by(Message.id.desc())
        )
    ).all()
    hidden = await hidden_from(db, actor)
    return [
        as_read(
            schemas.NoteOut(
                id=str(n.id),
                userId=str(n.sender_id),
                userName=user_name or "",
                body=n.body,
                createdAt=n.created_at,
            ),
            hidden,
        )
        for n, user_name in rows
    ]


async def add_note(
    db: AsyncSession, actor: Actor, conversation_id: int, data: schemas.NoteInput
) -> schemas.MessageOut:
    """An internal note in the timeline. Stored as direction 'note', status 'internal', which the
    send queue never claims, so it can never reach the customer. Mentioned teammates become
    collaborators and are notified."""
    thread = await get_conversation(db, actor, conversation_id)
    tenant_id = actor.session.tenant_id
    mentions: list[int] = []
    for user_id in dict.fromkeys(int(m) for m in data.mentions):
        if user_id == actor.user.id:
            continue
        if not await active_member(db, tenant_id, user_id):
            raise ApiError("not_in_company", "A mentioned person is not in this company.", 422)
        mentions.append(user_id)
    note = Message(
        tenant_id=tenant_id,
        connection_id=thread.connection_id,
        conversation_id=thread.id,
        direction="note",
        kind="note",
        body=data.body.strip(),
        payload={"mentions": mentions},
        sender_id=actor.user.id,
        status="internal",
    )
    db.add(note)
    await db.flush()
    added = []
    for user_id in mentions:
        if await routing.add_member(db, thread, user_id, actor.user.id):
            added.append(await routing.name_of(db, user_id))
    if added:
        routing.system_event(
            db,
            thread,
            f"{actor.user.name} added {', '.join(added)} (mentioned in a note)",
            "members",
            actor.user.id,
        )
    await db.flush()
    routing.notify(
        tenant_id,
        mentions,
        {
            "title": f"{actor.user.name} mentioned you",
            "body": note.body,
            "url": f"/inbox?c={thread.id}",
            "tag": f"chat-note-{note.id}",
        },
    )
    record(
        db,
        "whatsapp.note_added",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={
            "conversation_id": thread.id,
            "message_id": note.id,
            "mentions": ",".join(map(str, mentions)),
        },
    )
    return message_out(note, actor.user.name)


async def add_collaborator(
    db: AsyncSession, actor: Actor, conversation_id: int, user_id: int
) -> schemas.ConversationOut:
    thread = await get_conversation(db, actor, conversation_id)
    if not await active_member(db, actor.session.tenant_id, user_id):
        raise ApiError("not_in_company", "That person is not in this company.", 422)
    if user_id == thread.assigned_user_id:
        raise ApiError("already_assigned", "This person already has the chat.", 409)
    if await routing.add_member(db, thread, user_id, actor.user.id):
        name = await routing.name_of(db, user_id)
        text = (
            f"{actor.user.name} joined as a collaborator"
            if user_id == actor.user.id
            else f"{actor.user.name} added {name} as a collaborator"
        )
        routing.system_event(db, thread, text, "members", actor.user.id, added=user_id)
        await db.flush()
        if user_id != actor.user.id:
            routing.notify(
                actor.session.tenant_id,
                [user_id],
                {
                    "title": f"{actor.user.name} added you to a chat",
                    "body": thread.last_message_body or "",
                    "url": f"/inbox?c={thread.id}",
                    "tag": f"chat-{thread.id}",
                },
            )
    return await one(db, actor, conversation_id)


async def remove_collaborator(
    db: AsyncSession, actor: Actor, conversation_id: int, user_id: int
) -> schemas.ConversationOut | None:
    thread = await get_conversation(db, actor, conversation_id)
    if user_id != actor.user.id and "leads:write" not in actor.permissions:
        raise ApiError("forbidden", "You can only remove yourself from a chat.", 403)
    gone = await db.execute(
        delete(ConversationMember).where(
            ConversationMember.conversation_id == thread.id,
            ConversationMember.user_id == user_id,
        )
    )
    if gone.rowcount:  # type: ignore[attr-defined]
        name = await routing.name_of(db, user_id)
        text = (
            f"{actor.user.name} left the chat"
            if user_id == actor.user.id
            else f"{actor.user.name} removed {name}"
        )
        routing.system_event(db, thread, text, "members", actor.user.id, removed=user_id)
        await db.flush()
    # Leaving may mean you can no longer see it: then the answer is null.
    rows = await conversations(db, actor, conversation_id=conversation_id)
    return rows[0] if rows else None


async def agent_status(db: AsyncSession, actor: Actor) -> schemas.AgentStatusOut:
    tenant_id = actor.session.tenant_id
    row = await db.scalar(
        select(ChatAgentStatus).where(
            ChatAgentStatus.tenant_id == tenant_id, ChatAgentStatus.user_id == actor.user.id
        )
    )
    return schemas.AgentStatusOut(
        status=row.status if row else "available",
        maxOpen=row.max_open if row else 0,
        openChats=await routing.open_chats(db, tenant_id, actor.user.id),
    )


async def set_agent_status(
    db: AsyncSession, actor: Actor, data: schemas.AgentStatusInput
) -> schemas.AgentStatusOut:
    await db.execute(
        insert(ChatAgentStatus)
        .values(
            tenant_id=actor.session.tenant_id,
            user_id=actor.user.id,
            status=data.status,
            max_open=data.maxOpen,
        )
        .on_conflict_do_update(
            constraint="uq_chat_agent_status",
            set_={"status": data.status, "max_open": data.maxOpen, "updated_at": func.now()},
        )
    )
    return await agent_status(db, actor)


async def agents(db: AsyncSession, actor: Actor) -> list[schemas.AgentOut]:
    """The company's people with their chat status and load, for assigning and @mentions."""
    tenant_id = actor.session.tenant_id
    open_count = (
        select(func.count(Conversation.id))
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.assigned_user_id == Membership.user_id,
            Conversation.status.in_(routing.OPEN_STATES),
        )
        .correlate(Membership)
        .scalar_subquery()
    )
    rows = (
        await db.execute(
            select(User.id, User.name, ChatAgentStatus.status, ChatAgentStatus.max_open, open_count)
            .select_from(Membership)
            .join(User, User.id == Membership.user_id)
            .outerjoin(
                ChatAgentStatus,
                and_(
                    ChatAgentStatus.tenant_id == tenant_id,
                    ChatAgentStatus.user_id == Membership.user_id,
                ),
            )
            .where(Membership.tenant_id == tenant_id, Membership.status == "active")
            .order_by(User.name)
        )
    ).all()
    return [
        schemas.AgentOut(
            userId=str(uid),
            name=name,
            status=status or "available",
            openChats=int(count or 0),
            maxOpen=int(cap or 0),
        )
        for uid, name, status, cap, count in rows
    ]


async def routing_settings(db: AsyncSession, number_id: int | None = None) -> schemas.RoutingOut:
    row = await number(db, number_id)
    crm_name = (
        await db.scalar(select(CrmWorkspace.name).where(CrmWorkspace.id == row.crm_id))
        if row.crm_id
        else None
    )
    return schemas.RoutingOut(
        slaFirstMinutes=row.sla_first_minutes,
        slaNextMinutes=row.sla_next_minutes,
        reassignMinutes=row.reassign_minutes,
        crmId=str(row.crm_id) if row.crm_id else None,
        crmName=crm_name,
        closedLeadRule=row.closed_lead_rule,
        fallbackUserId=str(row.fallback_user_id) if row.fallback_user_id else None,
        rules=[
            {"keyword": str(r["keyword"]), "userId": str(r["userId"])} for r in row.assign_rules
        ],
    )


async def set_routing(
    db: AsyncSession, actor: Actor, data: schemas.RoutingInput, number_id: int | None = None
) -> schemas.RoutingOut:
    from janus_api.plugins.service import scope_of, validate_crm

    tenant_id = actor.session.tenant_id
    row = await managed_number(db, actor, number_id)
    # Chats are filed only in a workspace the person may use (none: the default one).
    await validate_crm(db, await scope_of(db, actor), data.crmId)
    for user_id in {r.userId for r in data.rules} | (
        {data.fallbackUserId} if data.fallbackUserId else set()
    ):
        if not await active_member(db, tenant_id, int(user_id)):
            raise ApiError("not_in_company", "That person is not in this company.", 422)
    row.sla_first_minutes = data.slaFirstMinutes
    row.sla_next_minutes = data.slaNextMinutes
    row.reassign_minutes = data.reassignMinutes
    row.crm_id = data.crmId
    row.closed_lead_rule = data.closedLeadRule
    row.fallback_user_id = data.fallbackUserId
    row.assign_rules = [{"keyword": r.keyword.strip(), "userId": int(r.userId)} for r in data.rules]
    await db.flush()
    from janus_api.plugins.service import sync_number

    await sync_number(db, row)
    record(
        db,
        "whatsapp.routing_changed",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"crm_id": data.crmId or 0, "rules": len(data.rules)},
    )
    return await routing_settings(db, row.connection_id)


async def events_after(
    db: AsyncSession, actor: Actor, after: int, limit: int = 200
) -> schemas.ChatFeedOut:
    """Changes since `after` to chats this person may see, oldest first. The live stream sends
    these; a browser that reconnects replays from its last id, so nothing is missed."""
    rows = (
        await db.scalars(
            select(ChatEvent)
            .where(ChatEvent.tenant_id == actor.session.tenant_id, ChatEvent.id > after)
            .order_by(ChatEvent.id)
            .limit(limit)
        )
    ).all()
    allowed = await visible_ids(db, actor, list({r.conversation_id for r in rows}))
    # The cursor moves past changes this person may not see too, so they never block the feed.
    return schemas.ChatFeedOut(
        cursor=str(rows[-1].id if rows else after),
        events=[
            schemas.ChatEventOut(id=str(r.id), conversationId=str(r.conversation_id), kind=r.kind)
            for r in rows
            if r.conversation_id in allowed
        ],
    )


async def last_event_id(db: AsyncSession, actor: Actor) -> int:
    return int(
        await db.scalar(
            select(func.max(ChatEvent.id)).where(ChatEvent.tenant_id == actor.session.tenant_id)
        )
        or 0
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
            id=str(r.id),
            title=r.title,
            body=r.body,
            shared=r.shared,
            createdAt=r.created_at,
            mine=r.user_id == actor.user.id,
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


FREE_SERVICE_PER_MONTH = 1000  # Meta: free service messages per number per month (Oct 2026).


async def usage(db: AsyncSession, number_id: int | None = None) -> schemas.UsageOut:
    """This India month's sends on the number, for the cost hint in the composer. Counts what
    Janus queued; messages typed elsewhere on the same number are not included."""
    row = await number(db, number_id)
    month_start = func.date_trunc("month", func.timezone("Asia/Kolkata", func.now()))
    since = func.timezone("Asia/Kolkata", month_start)
    counts = (
        await db.execute(
            select(
                func.count(Message.id).filter(Message.kind == "text"),
                func.count(Message.id).filter(Message.kind == "template"),
            ).where(
                Message.connection_id == row.connection_id,
                Message.direction == "outbound",
                Message.status.not_in(("failed", "queued")),
                Message.created_at >= since,
            )
        )
    ).one()
    return schemas.UsageOut(
        serviceThisMonth=int(counts[0] or 0),
        templatesThisMonth=int(counts[1] or 0),
        freeServicePerMonth=FREE_SERVICE_PER_MONTH,
    )


async def variables(db: AsyncSession, actor: Actor, conversation_id: int) -> dict[str, str]:
    """Values from the CRM for template parameters and quick replies ({{name}}, {{company}} …)."""
    thread = await get_conversation(db, actor, conversation_id)
    contact = await db.get(Contact, thread.contact_id)
    assert contact is not None
    lead = await db.get(Lead, thread.lead_id) if thread.lead_id else None
    owner = await routing.name_of(db, lead.owner_id) if lead and lead.owner_id else ""
    deal = (
        await db.scalar(
            select(Deal).where(Deal.lead_id == lead.id, Deal.tenant_id == lead.tenant_id)
        )
        if lead
        else None
    )
    account = await thread_number(db, thread)
    me = actor.user.name or ""
    values = {
        "name": contact.name or "",
        "first_name": (contact.name or "").split(" ")[0],
        "company": contact.company or "",
        "phone": contact.phone_e164 or "",
        "owner": owner,
        "agent": me,
        "agent_first_name": me.split(" ")[0],
        "business": account.verified_name or "",
        "deal": deal.name if deal else "",
        "deal_value": inr_exact(rupees_to_paise(deal.amount)) if deal else "",
    }
    # Filled into a reply its writer reads first: no value their field access hides.
    shown: dict[str, str] = field_security.redact_all(values, await hidden_from(db, actor))
    return shown


async def numbers_out(db: AsyncSession) -> list[schemas.ConnectionOut]:
    return [await connection_out(db, row) for row in await all_numbers(db)]


async def update_number(
    db: AsyncSession, actor: Actor, number_id: int, data: schemas.NumberUpdate
) -> schemas.ConnectionOut:
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    row = await managed_number(db, actor, number_id)
    if data.label is not None:
        row.label = data.label.strip()
    if data.isDefault:
        # One default per company (a unique index holds it): clear the old one first.
        await db.execute(
            update(WhatsAppConnection)
            .where(WhatsAppConnection.is_default.is_(True))
            .values(is_default=False)
        )
        await db.flush()
        row.is_default = True
    await db.flush()
    from janus_api.plugins.service import sync_number

    await sync_number(db, row)
    return await connection_out(db, row)


async def disconnect_number(db: AsyncSession, actor: Actor, number_id: int, ip: str) -> None:
    """Stops sending and receiving on the number. Chats and history stay; it can be connected
    again later with the same id."""
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    row = await managed_number(db, actor, number_id)
    source = await db.get(SourceConnection, row.connection_id)
    assert source is not None
    source.status = "disconnected"
    if row.is_default:
        row.is_default = False
        await db.flush()
        other = await db.scalar(
            select(WhatsAppConnection)
            .join(SourceConnection, SourceConnection.id == WhatsAppConnection.connection_id)
            .where(
                SourceConnection.status == "connected",
                SourceConnection.tenant_id == row.tenant_id,
                WhatsAppConnection.tenant_id == row.tenant_id,
                WhatsAppConnection.channel.not_in(meta_chat.CHANNELS),
            )
            .order_by(WhatsAppConnection.id)
            .limit(1)
        )
        if other is not None:
            other.is_default = True
    await db.flush()
    from janus_api.plugins.service import sync_number

    await sync_number(db, row)
    record(
        db,
        "whatsapp.number_disconnected",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=ip,
        details={"connection_id": row.connection_id},
    )


async def check_health(db: AsyncSession, actor: Actor, number_id: int) -> schemas.ConnectionOut:
    """Asks the provider how the number is doing (quality, daily limit, name approval)."""
    row = await managed_number(db, actor, number_id, change=False)
    health = await providers.get(row.provider).health(providers.account_for(row))
    row.quality_rating = health.quality_rating[:20] or None
    row.messaging_limit = health.messaging_limit[:40] or None
    if health.display_phone:
        row.display_phone = health.display_phone[:80]
    if health.verified_name:
        row.verified_name = health.verified_name[:200]
    row.health_checked_at = now()
    await db.flush()
    from janus_api.plugins.service import sync_number

    if row.channel == "whatsapp":
        await sync_number(db, row)  # Meta answers again: an earlier warning is over.
    return await connection_out(db, row)


def signup_config() -> schemas.EmbeddedSignupConfig:
    s = get_settings()
    enabled = bool(s.meta_app_id and s.meta_secret and s.meta_es_config_id)
    return schemas.EmbeddedSignupConfig(
        enabled=enabled and bool(s.meta_graph_version),
        appId=s.meta_app_id if enabled else "",
        configId=s.meta_es_config_id if enabled else "",
        graphVersion=s.meta_graph_version if enabled else "",
        limits=list(SIGNUP_LIMITS),
    )


# Meta's limits as its docs state them (checked Nov 2026):
# https://developers.facebook.com/docs/whatsapp/embedded-signup/onboarding-customers-as-a-tech-provider
# https://developers.facebook.com/docs/whatsapp/overview/phone-numbers
# https://developers.facebook.com/docs/whatsapp/embedded-signup/custom-flows/onboarding-business-app-users
SIGNUP_LIMITS = (
    "One number per Facebook window: run Connect with Facebook again for each extra number.",
    "A new Meta business portfolio can register 2 WhatsApp numbers; Meta raises it to 20 once the "
    "business is verified or reaches a 2,000 messaging limit.",
    "Janus can bring in up to 10 new businesses a week until Meta finishes verifying Janus "
    "(then 200).",
    "Keeping the WhatsApp Business app on the phone needs app version 2.24.17 or later; groups, "
    "broadcast lists, disappearing and view-once messages stay on the phone only, and sending is "
    "limited to 20 messages a second.",
    "If you let Meta share your past chats, Janus adds the last 180 days for customers already in "
    "your CRM. Personal chats are not copied, and no leads are made from them.",
    "To send templates, add a payment method in WhatsApp Manager.",
)


async def embedded_signup(
    db: AsyncSession, actor: Actor, data: schemas.EmbeddedSignupInput, ip: str
) -> schemas.ConnectionOut:
    """Finishes "Connect with Facebook": trades Meta's one-time code for the business's token,
    subscribes our app to their account (so its webhooks reach Janus), and registers the number
    for the Cloud API unless the business keeps the WhatsApp Business app on it (coexistence),
    where the number is already registered."""
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    if data.phoneNumberId is not None:  # Before Meta's one-time code is spent.
        await _free_number(db, actor, data.phoneNumberId)
    if not signup_config().enabled:
        raise ApiError("embedded_signup_unavailable", "Connect with Facebook is not set up.", 503)
    s = get_settings()
    # The code is valid for a few minutes only (Embedded Signup → Implementation).
    token = await meta.exchange_code(s.meta_app_id, s.meta_secret, data.code)
    phone_id = data.phoneNumberId
    if phone_id is None:
        phone_id = await _number_on_phone(db, data.wabaId, token)
        await _free_number(db, actor, phone_id)
    await meta.request("POST", f"{data.wabaId}/subscribed_apps", token)
    phone = await meta.request(
        "GET",
        phone_id,
        token,
        params={"fields": "display_phone_number,verified_name,quality_rating"},
    )
    # Coexistence: Meta's session event says the number stays on the WhatsApp Business app
    # (FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING); Meta's own flag on the number confirms it.
    coexistence = data.coexistence or await _on_business_app(phone_id, token)
    pin = ""
    if not coexistence:
        # A Business app number is already registered and must never be registered again.
        pin = f"{secrets.randbelow(10**6):06d}"
        try:
            await meta.request(
                "POST",
                f"{phone_id}/register",
                token,
                payload={"messaging_product": "whatsapp", "pin": pin},
            )
        except ApiError as error:
            raise _register_error(error) from error
    row = await db.scalar(
        select(WhatsAppConnection).where(WhatsAppConnection.phone_number_id == phone_id)
    )
    if row is not None:
        source = await db.get(SourceConnection, row.connection_id)
        assert source is not None
    else:
        source = SourceConnection(
            tenant_id=tenant_id,
            name="WhatsApp Business",
            description="Connected with Facebook (Embedded Signup)",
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
            phone_number_id=phone_id,
            is_default=not await db.scalar(
                select(WhatsAppConnection.id).where(WhatsAppConnection.is_default.is_(True))
            ),
        )
        db.add(row)
    encrypt = cipher().encrypt
    row.provider = "meta_es"
    row.waba_id = data.wabaId
    row.label = data.label.strip() or row.label
    row.access_token_encrypted = encrypt(token.encode()).decode()
    # Not used for checking (our app's secret signs these webhooks); kept non-empty.
    row.app_secret_encrypted = encrypt(random_token().encode()).decode()
    row.verify_token_hash = digest(random_token())
    row.webhook_verified_at = now()
    row.provider_config = {
        "coexistence": "yes" if coexistence else "no",
        "business_id": data.businessId or "",
        **({"pin_encrypted": encrypt(pin.encode()).decode()} if pin else {}),
    }
    row.display_phone = str(phone.get("display_phone_number", ""))[:80]
    row.verified_name = str(phone.get("verified_name", ""))[:200]
    row.quality_rating = str(phone.get("quality_rating", ""))[:20] or None
    source.status = "connected"
    row.phone_sync, row.phone_sync_at = None, None
    if coexistence:
        phone_app.start(row)
    await db.flush()
    await link_plugin(db, row, source, actor.user.id)
    record(
        db,
        "whatsapp.embedded_signup",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": source.id, "coexistence": coexistence},
    )
    return await connection_out(db, row)


async def _free_number(db: AsyncSession, actor: Actor, phone_id: str) -> None:
    """One number belongs to one company in Janus (its webhooks can only be filed once)."""
    from janus_api.plugins.service import check_number

    await check_number(db, actor, phone_id)
    owner = (
        await db.execute(
            text("SELECT * FROM public.whatsapp_number_for_phone(:p)"), {"p": phone_id}
        )
    ).first()
    if owner is not None and int(owner.tenant_id) != actor.session.tenant_id:
        raise ApiError(
            "number_in_other_company",
            "This number is already connected to another company in Janus. Disconnect it there "
            "first.",
            409,
        )


async def _number_on_phone(db: AsyncSession, waba_id: str, token: str) -> str:
    """The number just shared, when Meta named only its account: the one on the WhatsApp Business
    app that Janus does not have yet."""
    listed = await meta.request(
        "GET", f"{waba_id}/phone_numbers", token, params={"fields": "id,is_on_biz_app"}
    )
    data = listed.get("data")
    ids = [
        str(n["id"])
        for n in (data if isinstance(data, list) else [])
        if isinstance(n, dict) and n.get("id") and n.get("is_on_biz_app") is True
    ]
    working = set(
        await db.scalars(
            select(WhatsAppConnection.phone_number_id)
            .join(SourceConnection, SourceConnection.id == WhatsAppConnection.connection_id)
            .where(WhatsAppConnection.phone_number_id.in_(ids))
            .where(SourceConnection.status == "connected")
        )
    )
    new = [i for i in ids if i not in working] or ids
    if len(new) != 1:
        raise ApiError(
            "number_unclear",
            "Facebook did not say which number you chose. Connect again and pick the number in "
            "the Facebook window.",
            422,
        )
    return new[0]


async def _on_business_app(phone_number_id: str, token: str) -> bool:
    """Meta's own word on whether the number is on the WhatsApp Business app (coexistence):
    is_on_biz_app on the phone number. False when Meta does not say."""
    try:
        info = await meta.request(
            "GET", phone_number_id, token, params={"fields": "is_on_biz_app,platform_type"}
        )
    except ApiError:
        return False
    return info.get("is_on_biz_app") is True


# Registering a number (Cloud API): https://developers.facebook.com/docs/whatsapp/cloud-api/reference/registration
REGISTER_WORDS = {
    "meta_133016": "Meta allows 10 registration tries per number in 72 hours and this number has "
    "used them. Try again after 72 hours.",
    "meta_133005": "This number has two-step verification with a PIN Janus does not know. Turn "
    "two-step verification off in WhatsApp Manager (or on the phone), then connect again.",
    "meta_133006": "Meta needs this number verified first: finish the phone verification in the "
    "Facebook window, then connect again.",
}


def _register_error(error: ApiError) -> ApiError:
    words = REGISTER_WORDS.get(error.code)
    if words is None:
        return error
    return ApiError(error.code, words, 422)


async def connect_provider(
    db: AsyncSession, actor: Actor, data: schemas.ProviderConnectInput, ip: str
) -> schemas.ConnectionOut:
    """Connects a number that stays on its provider. The key is checked with a real call before
    anything is saved, and where the provider allows it Janus sets its own webhook address there;
    otherwise the address is shown to paste into the provider's dashboard."""
    from janus_api.plugins.service import check_number

    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    provider = providers.get(data.provider)
    digits = re.sub(r"\D", "", data.phone)
    if len(digits) == 10:
        digits = "91" + digits  # An Indian number typed without the country code.
    config = {"phone": digits}
    if data.appId:
        config["app_id"] = data.appId
    if data.apiHost:
        config["api_host"] = providers.check_host(data.provider, data.apiHost)
    phone_id = f"{data.provider}:{digits}"
    await check_number(db, actor, phone_id)
    supplied = data.webhookSecret.get_secret_value().strip() if data.webhookSecret else ""
    webhook_secret = supplied or random_token()
    account = providers.Account(
        provider=data.provider,
        phone_id=phone_id,
        waba_id="",
        secret=data.apiKey.get_secret_value(),
        webhook_secret=webhook_secret,
        config=config,
    )
    health = await provider.health(account)  # Refuses a wrong key before anything is saved.
    row = await db.scalar(
        select(WhatsAppConnection).where(WhatsAppConnection.phone_number_id == phone_id)
    )
    if row is not None:
        source = await db.get(SourceConnection, row.connection_id)
        assert source is not None
    else:
        source = SourceConnection(
            tenant_id=tenant_id,
            name="WhatsApp Business",
            description=f"Through {providers.LABELS[data.provider]}",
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
            phone_number_id=phone_id,
            is_default=not await db.scalar(
                select(WhatsAppConnection.id).where(WhatsAppConnection.is_default.is_(True))
            ),
        )
        db.add(row)
    encrypt = cipher().encrypt
    row.provider = data.provider
    row.waba_id = ""
    row.label = data.label.strip() or row.label
    row.access_token_encrypted = encrypt(account.secret.encode()).decode()
    row.app_secret_encrypted = encrypt(webhook_secret.encode()).decode()
    row.verify_token_hash = digest(random_token())
    row.webhook_verified_at = now()
    row.provider_config = config
    row.display_phone = (health.display_phone or f"+{digits}")[:80]
    row.verified_name = (health.verified_name or row.verified_name or "")[:200]
    row.quality_rating = health.quality_rating[:20] or None
    row.health_checked_at = now()
    source.status = "connected"
    await db.flush()
    await link_plugin(db, row, source, actor.user.id)
    out = await connection_out(db, row)
    setup = getattr(provider, "set_webhook", None)
    registered = False
    if setup is not None and "inbound" in provider.capabilities:
        try:
            await setup(account, out.callbackUrl)
            registered = True
        except ApiError:
            pass  # The page shows the address (and secret) to paste by hand.
    out.webhookRegistered = registered
    # Shown once: the secret to put in the provider's dashboard when Janus could not set it
    # (or, for Interakt, the signing secret Janus made up for it). WATI has no place for one.
    if not registered and not supplied and data.provider != "wati":
        out.verifyToken = webhook_secret
    record(
        db,
        "whatsapp.provider_connected",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": source.id, "provider": data.provider},
    )
    return out


async def connect_mailbox(
    db: AsyncSession, actor: Actor, data: schemas.MailboxInput, ip: str
) -> schemas.ConnectionOut:
    """A mailbox as a chat channel. The SMTP login is tried before anything is saved; the reply
    shows the secret address to forward incoming mail to."""
    from janus_api.plugins.service import check_number

    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    address = str(data.address).lower()
    await check_number(db, actor, f"email:{address}")
    config = {
        "from_address": address,
        "from_name": data.fromName.strip(),
        "smtp_host": data.smtpHost.strip().lower(),
        "smtp_port": str(data.smtpPort),
        "smtp_security": data.smtpSecurity,
        "smtp_username": data.smtpUsername.strip(),
        "email_provider": "forwarding",
    }
    provider = providers.get("email")
    account = providers.Account(
        provider="email",
        phone_id=f"email:{address}",
        waba_id="",
        secret=data.smtpPassword.get_secret_value(),
        webhook_secret="",
        config=config,
    )
    await provider.health(account)
    row, _ = await save_mailbox(
        db,
        actor,
        address=address,
        provider="email",
        config=config,
        secret=account.secret,
        label=data.label,
        ip=ip,
    )
    if row.plugin_connection_id is not None:
        from janus_api.plugins.pulls import unschedule

        # Forwarded from now on: an earlier IMAP or sign-in polling for this inbox stops.
        await unschedule(db, tenant_id, row.plugin_connection_id)
    return await connection_out(db, row)


async def save_mailbox(
    db: AsyncSession,
    actor: Actor,
    *,
    address: str,
    provider: str,
    config: dict[str, str],
    secret: str,
    label: str,
    ip: str,
) -> tuple[WhatsAppConnection, SourceConnection]:
    """Saves a mailbox that was checked with its provider: forwarding + SMTP ("email"), IMAP +
    SMTP ("email_imap"), Microsoft 365 ("email_microsoft") or Gmail ("email_gmail"). The same
    address connected again keeps its chats and its plugin account; another company's inbox with
    that address is refused."""
    tenant_id = actor.session.tenant_id
    row = await db.scalar(
        select(WhatsAppConnection).where(WhatsAppConnection.phone_number_id == f"email:{address}")
    )
    if row is not None and row.tenant_id != tenant_id:
        raise ApiError("mailbox_taken", "This inbox is connected to another company.", 409)
    if row is not None:
        source = await db.get(SourceConnection, row.connection_id)
        assert source is not None
    else:
        source = SourceConnection(
            tenant_id=tenant_id,
            name="Email inbox",
            description=f"Mail to {address}",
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
            phone_number_id=f"email:{address}",
            channel="email",
            provider=provider,
            is_default=not await db.scalar(
                select(WhatsAppConnection.id).where(
                    WhatsAppConnection.tenant_id == tenant_id,
                    WhatsAppConnection.is_default.is_(True),
                )
            ),
        )
        db.add(row)
    encrypt = cipher().encrypt
    row.provider = provider
    row.waba_id = ""
    row.label = label.strip()[:80] or row.label or "Email"
    row.access_token_encrypted = encrypt(secret.encode()).decode()
    row.app_secret_encrypted = encrypt(random_token().encode()).decode()
    row.verify_token_hash = digest(random_token())
    row.webhook_verified_at = now()
    row.provider_config = config
    row.display_phone = address[:80]
    row.verified_name = config.get("from_name", "")[:200]
    row.health_checked_at = now()
    source.status = "connected"
    await db.flush()
    await link_plugin(db, row, source, actor.user.id)
    record(
        db,
        "whatsapp.mailbox_connected",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": source.id, "provider": provider},
    )
    return row, source
