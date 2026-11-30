"""DPDP Act 2023: the consent log, the company's privacy settings and data principal requests
(migration 0410)."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    SmallInteger,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class ConsentEvent(Base):
    """One consent given or withdrawn by one person for one purpose. Never edited."""

    __tablename__ = "crm_consent_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "contact_id"],
            ["contacts.tenant_id", "contacts.id"],
            ondelete="CASCADE",
            name="fk_crm_consent_events_contact",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    contact_id: Mapped[int] = mapped_column(BigInteger)
    purpose: Mapped[str] = mapped_column(String(20))
    action: Mapped[str] = mapped_column(String(10))
    source: Mapped[str] = mapped_column(String(30))
    notice_version: Mapped[str] = mapped_column(String(40), default="", server_default="")
    note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    recorded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PrivacySettings(Base):
    __tablename__ = "privacy_settings"
    id = None  # type: ignore[assignment]
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), primary_key=True)
    grievance_name: Mapped[str] = mapped_column(String(160), default="", server_default="")
    grievance_email: Mapped[str] = mapped_column(String(320), default="", server_default="")
    retention_note: Mapped[str] = mapped_column(String(2000), default="", server_default="")
    due_days: Mapped[int] = mapped_column(SmallInteger, default=30, server_default="30")
    notice_version: Mapped[str] = mapped_column(String(40), default="v1", server_default="v1")
    public_key: Mapped[str] = mapped_column(String(40))
    public_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PrivacyRequest(Base):
    __tablename__ = "privacy_requests"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30))
    channel: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    requester_name: Mapped[str] = mapped_column(String(160), default="", server_default="")
    requester_email: Mapped[str] = mapped_column(String(320), default="", server_default="")
    requester_phone: Mapped[str] = mapped_column(String(20), default="", server_default="")
    details: Mapped[str] = mapped_column(String(4000), default="", server_default="")
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    verification: Mapped[str] = mapped_column(
        String(20), default="unverified", server_default="unverified"
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verify_hash: Mapped[str | None] = mapped_column(String(64))
    verify_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_on: Mapped[date | None] = mapped_column(Date)
    assignee_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    notes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    resolution: Mapped[str] = mapped_column(String(2000), default="", server_default="")
    erasure: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ip_hash: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
