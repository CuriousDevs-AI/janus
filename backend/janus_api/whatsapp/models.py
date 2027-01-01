from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class WhatsAppConnection(Base):
    __tablename__ = "whatsapp_connections"
    __table_args__ = (
        UniqueConstraint("connection_id"),
        UniqueConstraint("phone_number_id"),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["source_connections.tenant_id", "source_connections.id"],
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    connection_id: Mapped[int] = mapped_column(BigInteger)
    waba_id: Mapped[str] = mapped_column(String(40))
    phone_number_id: Mapped[str] = mapped_column(String(40))
    display_phone: Mapped[str] = mapped_column(String(80))
    verified_name: Mapped[str] = mapped_column(String(200))
    access_token_encrypted: Mapped[str] = mapped_column(String)
    app_secret_encrypted: Mapped[str] = mapped_column(String)
    verify_token_hash: Mapped[str] = mapped_column(String(64))
    webhook_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Routing (migration 0132): the workspace this number feeds, what a known customer whose leads
    # are all closed gets ("new" lead or "reopen" the last), keyword rules, and who is told when
    # nobody can take a chat.
    crm_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("crm_workspaces.id"))
    closed_lead_rule: Mapped[str] = mapped_column(String(10), server_default="new")
    assign_rules: Mapped[list[dict[str, object]]] = mapped_column(JSONB, server_default="[]")
    fallback_user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    # Timers (0133): reply targets for the first and later answers, and the no-reply reassign.
    sla_first_minutes: Mapped[int | None] = mapped_column(Integer)
    sla_next_minutes: Mapped[int | None] = mapped_column(Integer)
    reassign_minutes: Mapped[int | None] = mapped_column(Integer)
    # Numbers and providers (0134). Secrets (token, API key) stay in access_token_encrypted;
    # provider_config holds only non-secret settings (app id, API host, sender number).
    provider: Mapped[str] = mapped_column(String(20), server_default="meta")
    # 'whatsapp' or 'email' (0135): a mailbox is a channel account like a number.
    channel: Mapped[str] = mapped_column(String(10), server_default="whatsapp")
    label: Mapped[str] = mapped_column(String(80), server_default="")
    is_default: Mapped[bool] = mapped_column(Boolean, server_default="false")
    provider_config: Mapped[dict[str, str]] = mapped_column(JSONB, server_default="{}")
    routing_status: Mapped[str | None] = mapped_column(String(20))
    quality_rating: Mapped[str | None] = mapped_column(String(20))
    messaging_limit: Mapped[str | None] = mapped_column(String(40))
    health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # The plugin account (0152). Its first route's CRM is mirrored into crm_id above.
    plugin_connection_id: Mapped[int | None] = mapped_column(BigInteger)
    # A number that stays on the phone (0578): how far asking Meta for its contacts and past
    # chats is, and when the worker tries next (whatsapp/phone_app.py).
    phone_sync: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    phone_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Conversation(Base):
    __tablename__ = "whatsapp_conversations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "connection_id", "contact_id"),
        UniqueConstraint("tenant_id", "connection_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["source_connections.tenant_id", "source_connections.id"],
        ),
        ForeignKeyConstraint(["tenant_id", "contact_id"], ["contacts.tenant_id", "contacts.id"]),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    connection_id: Mapped[int] = mapped_column(BigInteger)
    contact_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), server_default="open")
    assigned_user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    unread_count: Mapped[int] = mapped_column(Integer, server_default="0")
    priority: Mapped[str] = mapped_column(String(10), server_default="normal")
    last_message_body: Mapped[str | None] = mapped_column(String(200))
    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_message_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lead_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("leads.id", ondelete="SET NULL")
    )
    crm_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("crm_workspaces.id"))
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_reason: Mapped[str | None] = mapped_column(String(30))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The customer is waiting for an answer since (cleared when the team replies).
    awaiting_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sla_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reassigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    subject: Mapped[str | None] = mapped_column(String(500))
    # The customer's id on this channel: Page- or Instagram-scoped (0200), or WhatsApp's
    # business-scoped user id (0579, whatsapp/identity.py).
    external_id: Mapped[str | None] = mapped_column(String(140))
    username: Mapped[str | None] = mapped_column(String(80))
    # Meta does not give us their number now: replies go to the id.
    number_hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class ConversationMember(Base):
    """A collaborator: a teammate who follows the chat and may write notes in it."""

    __tablename__ = "conversation_members"
    __table_args__ = (
        UniqueConstraint("conversation_id", "user_id", name="uq_conversation_members"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("whatsapp_conversations.id", ondelete="CASCADE")
    )
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    added_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChatAgentStatus(Base):
    """Whether a person takes new chats now (available / busy / away) and how many at most."""

    __tablename__ = "chat_agent_status"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", name="uq_chat_agent_status"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(10), server_default="available")
    max_open: Mapped[int] = mapped_column(Integer, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChatEvent(Base):
    """One change to a chat, written by database triggers; the live stream replays from an id."""

    __tablename__ = "chat_events"
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    conversation_id: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationTag(Base):
    __tablename__ = "conversation_tags"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    name: Mapped[str] = mapped_column(String(50))
    color: Mapped[str] = mapped_column(String(20), server_default="gray")


class ConversationTagLink(Base):
    __tablename__ = "conversation_tag_links"
    __table_args__ = (UniqueConstraint("conversation_id", "tag_id"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    conversation_id: Mapped[int] = mapped_column(BigInteger, index=True)
    tag_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("conversation_tags.id", ondelete="CASCADE")
    )


class QuickReply(Base):
    __tablename__ = "quick_replies"
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(100))
    body: Mapped[str] = mapped_column(String(4096))
    shared: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Message(Base):
    __tablename__ = "whatsapp_messages"
    __table_args__ = (
        UniqueConstraint("connection_id", "provider_id"),
        UniqueConstraint("tenant_id", "conversation_id", "client_key"),
        UniqueConstraint("callback_token"),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id", "conversation_id"],
            [
                "whatsapp_conversations.tenant_id",
                "whatsapp_conversations.connection_id",
                "whatsapp_conversations.id",
            ],
        ),
        CheckConstraint("direction IN ('inbound', 'outbound', 'note', 'system')"),
        CheckConstraint(
            "status IN ('received', 'queued', 'sending', 'accepted', 'sent', "
            "'delivered', 'read', 'failed', 'unknown', 'internal')"
        ),
        # Notes and system events are never sendable: the queue only claims 'queued'.
        CheckConstraint("(direction IN ('note', 'system')) = (status = 'internal')"),
        Index("ix_whatsapp_outbox", "id", postgresql_where=text("status IN ('queued', 'sending')")),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    connection_id: Mapped[int] = mapped_column(BigInteger)
    conversation_id: Mapped[int] = mapped_column(BigInteger, index=True)
    direction: Mapped[str] = mapped_column(String(10))
    kind: Mapped[str] = mapped_column(String(30))
    body: Mapped[str] = mapped_column(String(12000))
    payload: Mapped[dict[str, object]] = mapped_column(JSONB)
    provider_id: Mapped[str | None] = mapped_column(String(512))
    callback_token: Mapped[str | None] = mapped_column(String(64))
    client_key: Mapped[str | None] = mapped_column(String(128))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    sender_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(20))
    error_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reply_to_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("whatsapp_messages.id"))
    media_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("chat_media.id"))
    # {"customer": "👍", "team": "🙏"}: the latest reaction from each side.
    reactions: Mapped[dict[str, str]] = mapped_column(JSONB, server_default="{}")
    # 'phone': typed in the WhatsApp Business app on the same number (coexistence echo).
    source: Mapped[str] = mapped_column(String(10), server_default="janus")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    subject: Mapped[str | None] = mapped_column(String(500))


class ChatMedia(Base):
    """A file in a chat, kept in our own storage (Meta's download links expire)."""

    __tablename__ = "chat_media"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("whatsapp_conversations.id", ondelete="CASCADE")
    )
    direction: Mapped[str] = mapped_column(String(10))
    provider_media_id: Mapped[str | None] = mapped_column(String(200))
    mime_type: Mapped[str] = mapped_column(String(120), server_default="")
    filename: Mapped[str] = mapped_column(String(255), server_default="")
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    storage_key: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(12), server_default="pending")
    error_code: Mapped[str | None] = mapped_column(String(60))
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
