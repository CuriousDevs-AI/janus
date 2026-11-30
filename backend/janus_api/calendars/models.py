"""Tables from migration 0340: calendar connections and their busy times, event links, push jobs,
ICS feeds, booking pages, bookings and the public form's attempts."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class CalendarConnection(Base):
    __tablename__ = "calendar_connections"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    provider: Mapped[str] = mapped_column(String(20))
    account_email: Mapped[str] = mapped_column(String(320), server_default="")
    credentials_encrypted: Mapped[str] = mapped_column(Text)
    access_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), server_default="connected")
    last_error: Mapped[str] = mapped_column(String(300), server_default="")
    sync_cursor: Mapped[str | None] = mapped_column(Text)
    sync_window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_sync_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    failures: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CalendarBusy(Base):
    __tablename__ = "calendar_busy"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    connection_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("calendar_connections.id", ondelete="CASCADE")
    )
    external_id: Mapped[str] = mapped_column(Text)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CalendarEventLink(Base):
    __tablename__ = "calendar_event_links"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    activity_id: Mapped[int] = mapped_column(BigInteger)
    connection_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("calendar_connections.id", ondelete="CASCADE")
    )
    external_id: Mapped[str] = mapped_column(Text)
    synced_hash: Mapped[str] = mapped_column(String(64), server_default="")
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CalendarFeed(Base):
    __tablename__ = "calendar_feeds"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BookingPage(Base):
    __tablename__ = "booking_pages"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    slug: Mapped[str] = mapped_column(String(40), unique=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    crm_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("crm_workspaces.id"))
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(1000), server_default="")
    durations: Mapped[list[int]] = mapped_column(ARRAY(Integer), server_default="{30}")
    timezone: Mapped[str] = mapped_column(String(60), server_default="Asia/Kolkata")
    working_hours: Mapped[dict[str, Any]] = mapped_column(JSONB)
    buffer_before: Mapped[int] = mapped_column(Integer, server_default="0")
    buffer_after: Mapped[int] = mapped_column(Integer, server_default="0")
    min_notice_minutes: Mapped[int] = mapped_column(Integer, server_default="120")
    max_days_ahead: Mapped[int] = mapped_column(Integer, server_default="30")
    questions: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    location_kind: Mapped[str] = mapped_column(String(20), server_default="phone")
    location_detail: Mapped[str] = mapped_column(String(500), server_default="")
    team_member_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), server_default="{}")
    rr_cursor: Mapped[int] = mapped_column(Integer, server_default="-1")
    whatsapp_template_id: Mapped[int | None] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    window_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_gets: Mapped[int] = mapped_column(Integer, server_default="0")
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Booking(Base):
    __tablename__ = "bookings"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    page_id: Mapped[int] = mapped_column(BigInteger)
    assigned_to: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    lead_id: Mapped[int | None] = mapped_column(BigInteger)
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    activity_id: Mapped[int | None] = mapped_column(BigInteger)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    name: Mapped[str] = mapped_column(String(160))
    phone: Mapped[str | None] = mapped_column(String(16))
    email: Mapped[str | None] = mapped_column(String(320))
    requirement: Mapped[str] = mapped_column(String(2000), server_default="")
    status: Mapped[str] = mapped_column(String(20), server_default="confirmed")
    manage_hash: Mapped[str] = mapped_column(String(64), unique=True)
    email_status: Mapped[str] = mapped_column(String(30), server_default="skipped")
    whatsapp_status: Mapped[str] = mapped_column(String(40), server_default="skipped")
    reschedule_count: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BookingAttempt(Base):
    __tablename__ = "booking_attempts"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    page_id: Mapped[int] = mapped_column(BigInteger)
    ip_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
