"""Unified message template models for omnichannel template management."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class MessageTemplate(Base):
    """A reusable message template for any channel (email, whatsapp, instagram)."""

    __tablename__ = "message_templates"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('email', 'whatsapp', 'instagram')",
            name="ck_message_templates_channel",
        ),
        CheckConstraint(
            "status IN ('draft', 'active', 'ready', 'submitted', 'pending_review', "
            "'approved', 'rejected', 'paused', 'disabled', 'archived')",
            name="ck_message_templates_status",
        ),
        Index("ix_message_templates_tenant_channel", "tenant_id", "channel"),
        Index("ix_message_templates_tenant_status", "tenant_id", "status"),
    )

    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    name: Mapped[str] = mapped_column(String(200))
    channel: Mapped[str] = mapped_column(String(20))
    category: Mapped[str | None] = mapped_column(String(50))
    language: Mapped[str] = mapped_column(String(20), server_default="en")
    description: Mapped[str] = mapped_column(Text, server_default="")
    status: Mapped[str] = mapped_column(String(20), server_default="draft")

    # Email-specific fields
    subject: Mapped[str] = mapped_column(String(500), server_default="")
    preheader: Mapped[str] = mapped_column(String(250), server_default="")
    sender_name: Mapped[str] = mapped_column(String(200), server_default="")
    sender_email: Mapped[str] = mapped_column(String(200), server_default="")
    reply_to: Mapped[str] = mapped_column(String(200), server_default="")
    body_html: Mapped[str] = mapped_column(Text, server_default="")
    body_text: Mapped[str] = mapped_column(Text, server_default="")

    # WhatsApp-specific fields stored as structured JSON
    # components: {header: {type, text?, format?}, body: {text}, footer: {text}, buttons: [...]}
    components: Mapped[dict[str, object] | None] = mapped_column(JSONB)

    # Shared fields
    variables: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    tags: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    folder: Mapped[str | None] = mapped_column(String(100))

    # WhatsApp approval tracking
    provider_template_id: Mapped[str | None] = mapped_column(String(200))
    provider_status: Mapped[str | None] = mapped_column(String(50))
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quality_rating: Mapped[str | None] = mapped_column(String(20))

    # Template family and format
    parameter_format: Mapped[str] = mapped_column(String(20), server_default="positional")
    family_key: Mapped[str | None] = mapped_column(String(512))
    kind: Mapped[str] = mapped_column(String(20), server_default="template")
    edits_today: Mapped[int] = mapped_column(Integer, server_default="0")
    edits_month: Mapped[int] = mapped_column(Integer, server_default="0")
    last_edit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Metadata
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    usage_count: Mapped[int] = mapped_column(Integer, server_default="0")
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    created_by: Mapped[int] = mapped_column(BigInteger)
    updated_by: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TemplateVersion(Base):
    """Tracks historical versions of a template for audit and rollback."""

    __tablename__ = "template_versions"
    __table_args__ = (
        Index("ix_template_versions_template", "template_id"),
    )

    template_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("message_templates.id", ondelete="CASCADE")
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB)
    changed_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
