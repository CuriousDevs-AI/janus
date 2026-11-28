"""Channel connection and outbound pipeline models."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class ChannelConnection(Base):
    """A connected sending channel (WhatsApp WABA, email domain, Gmail, Microsoft)."""

    __tablename__ = "channel_connections"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('whatsapp', 'email')",
            name="ck_channel_connections_channel",
        ),
        CheckConstraint(
            "provider IN ('meta_cloud', 'sandbox', 'smtp', 'ses', 'gmail_send', 'microsoft_send')",
            name="ck_channel_connections_provider",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'suspended', 'disconnected')",
            name="ck_channel_connections_status",
        ),
        Index("ix_channel_connections_tenant", "tenant_id"),
    )

    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    channel: Mapped[str] = mapped_column(String(20))
    provider: Mapped[str] = mapped_column(String(30))
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), server_default="pending")

    # WhatsApp-specific
    waba_id: Mapped[str | None] = mapped_column(String(40))
    phone_number_id: Mapped[str | None] = mapped_column(String(40))
    display_phone: Mapped[str | None] = mapped_column(String(80))
    verified_name: Mapped[str | None] = mapped_column(String(200))
    business_token_encrypted: Mapped[str | None] = mapped_column(Text)
    app_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    verify_token_hash: Mapped[str | None] = mapped_column(String(64))
    webhook_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    connection_mode: Mapped[str | None] = mapped_column(String(20))  # embedded_signup | manual
    phone_quality: Mapped[str | None] = mapped_column(String(20))
    messaging_limit: Mapped[str | None] = mapped_column(String(20))

    # Email-specific
    sending_domain: Mapped[str | None] = mapped_column(String(255))
    sender_email: Mapped[str | None] = mapped_column(String(255))
    sender_name: Mapped[str | None] = mapped_column(String(200))
    smtp_config_encrypted: Mapped[str | None] = mapped_column(Text)
    spf_verified: Mapped[bool] = mapped_column(Boolean, server_default="false")
    dkim_verified: Mapped[bool] = mapped_column(Boolean, server_default="false")
    dmarc_verified: Mapped[bool] = mapped_column(Boolean, server_default="false")

    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class TemplateParameter(Base):
    """A single parameter in a template, mapped to a CRM field."""

    __tablename__ = "template_parameters"
    __table_args__ = (
        Index("ix_template_parameters_template", "template_id"),
    )

    template_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("message_templates.id", ondelete="CASCADE")
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    position: Mapped[int] = mapped_column(Integer)
    param_name: Mapped[str] = mapped_column(String(100))
    crm_field: Mapped[str] = mapped_column(String(100))
    sample_value: Mapped[str] = mapped_column(String(500), server_default="")
    fallback_value: Mapped[str] = mapped_column(String(500), server_default="")


class TemplateStatusHistory(Base):
    """Every status change from the provider, kept for audit."""

    __tablename__ = "template_status_history"
    __table_args__ = (
        Index("ix_template_status_history_template", "template_id"),
    )

    template_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("message_templates.id", ondelete="CASCADE")
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    old_status: Mapped[str | None] = mapped_column(String(30))
    new_status: Mapped[str] = mapped_column(String(30))
    reason: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(30))  # webhook, api, user
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OutboundMessage(Base):
    """Central outbound log for every channel and module."""

    __tablename__ = "messages_outbound"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('whatsapp', 'email')",
            name="ck_outbound_channel",
        ),
        CheckConstraint(
            "status IN ('queued', 'sending', 'sent', 'delivered', 'read', "
            "'failed', 'bounced', 'complained', 'unsubscribed')",
            name="ck_outbound_status",
        ),
        Index("ix_outbound_tenant_contact", "tenant_id", "contact_id"),
        Index("ix_outbound_tenant_status", "tenant_id", "status"),
        Index(
            "ix_outbound_queue",
            "id",
            postgresql_where=text("status IN ('queued', 'sending')"),
        ),
    )

    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    channel: Mapped[str] = mapped_column(String(20))
    provider: Mapped[str] = mapped_column(String(30))
    connection_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("channel_connections.id")
    )
    template_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("message_templates.id")
    )
    template_version: Mapped[int | None] = mapped_column(Integer)
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    recipient: Mapped[str] = mapped_column(String(320))
    rendered_params: Mapped[dict | None] = mapped_column(JSONB)
    category: Mapped[str | None] = mapped_column(String(50))
    consent_checked: Mapped[bool] = mapped_column(Boolean, server_default="false")
    window_checked: Mapped[bool] = mapped_column(Boolean, server_default="false")
    estimated_cost: Mapped[float | None] = mapped_column(Numeric(10, 4))
    provider_message_id: Mapped[str | None] = mapped_column(String(512))
    status: Mapped[str] = mapped_column(String(20), server_default="queued")
    error_code: Mapped[str | None] = mapped_column(String(80))
    source_module: Mapped[str | None] = mapped_column(String(30))  # inbox, sequence, automation, broadcast, invoice, ai
    source_id: Mapped[str | None] = mapped_column(String(100))
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    sender_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    payload: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SuppressionEntry(Base):
    """Contacts suppressed from outbound (bounced, complained, unsubscribed)."""

    __tablename__ = "suppression_list"
    __table_args__ = (
        CheckConstraint(
            "reason IN ('bounce', 'complaint', 'unsubscribe', 'manual')",
            name="ck_suppression_reason",
        ),
        Index("ix_suppression_tenant_recipient", "tenant_id", "recipient", unique=True),
    )

    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    channel: Mapped[str] = mapped_column(String(20))
    recipient: Mapped[str] = mapped_column(String(320))
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(20))
    source: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SendingDomain(Base):
    """Email sending domain with DNS record tracking."""

    __tablename__ = "sending_domains"
    __table_args__ = (
        Index("ix_sending_domains_tenant", "tenant_id"),
    )

    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    domain: Mapped[str] = mapped_column(String(255))
    spf_record: Mapped[str | None] = mapped_column(Text)
    dkim_selector: Mapped[str | None] = mapped_column(String(100))
    dkim_public_key: Mapped[str | None] = mapped_column(Text)
    dmarc_record: Mapped[str | None] = mapped_column(Text)
    spf_verified: Mapped[bool] = mapped_column(Boolean, server_default="false")
    dkim_verified: Mapped[bool] = mapped_column(Boolean, server_default="false")
    dmarc_verified: Mapped[bool] = mapped_column(Boolean, server_default="false")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class WhatsAppRateCard(Base):
    """Cost per message by category and country, with effective dates."""

    __tablename__ = "whatsapp_rate_cards"
    __table_args__ = (
        Index("ix_rate_card_lookup", "category", "country_code", "effective_from"),
    )

    category: Mapped[str] = mapped_column(String(30))
    country_code: Mapped[str] = mapped_column(String(5))
    cost_per_message: Mapped[float] = mapped_column(Numeric(10, 6))
    currency: Mapped[str] = mapped_column(String(3), server_default="USD")
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    placeholder: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
