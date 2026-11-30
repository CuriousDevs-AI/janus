from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class Tenant(Base):
    __tablename__ = "tenants"
    name: Mapped[str] = mapped_column(String(160))
    display_name: Mapped[str] = mapped_column(String(160), server_default="")
    legal_name: Mapped[str] = mapped_column(String(200), server_default="")
    logo_url: Mapped[str] = mapped_column(String(500), server_default="")
    website: Mapped[str] = mapped_column(String(300), server_default="")
    timezone: Mapped[str] = mapped_column(default="Asia/Kolkata")
    industry: Mapped[str] = mapped_column(String(120), server_default="")
    company_size: Mapped[str] = mapped_column(String(80), server_default="")
    business_model: Mapped[str] = mapped_column(String(20), server_default="")
    country: Mapped[str] = mapped_column(String(80), server_default="India")
    address: Mapped[str] = mapped_column(String(500), server_default="")
    default_language: Mapped[str] = mapped_column(String(10), server_default="en")
    date_format: Mapped[str] = mapped_column(String(20), server_default="DD/MM/YYYY")
    currency: Mapped[str] = mapped_column(String(10), server_default="INR")
    fiscal_year_start: Mapped[str] = mapped_column(String(10), server_default="04-01")
    contact_email: Mapped[str] = mapped_column(String(320), server_default="")
    contact_phone: Mapped[str] = mapped_column(String(30), server_default="")
    business_hours: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text('\'{"start":"09:00","end":"18:00"}\'::jsonb')
    )
    default_channel: Mapped[str] = mapped_column(String(20), server_default="whatsapp")
    # The sign-in policy (migration 0171): two-step sign-in for everyone, set by the Owner, and
    # signing a device out after this many minutes unused (None: only the 30-day session limit).
    require_two_step: Mapped[bool] = mapped_column(server_default="false", default=False)
    idle_timeout_minutes: Mapped[int | None] = mapped_column()
    # Approved networks (migration 0260, auth/ip_allowlist.py): while on, signing in to this
    # company and every signed-in request must come from one of these [{"cidr", "label"}].
    ip_allowlist_enabled: Mapped[bool] = mapped_column(server_default="false", default=False)
    ip_allowlist: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), default=list
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Role(Base):
    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("tenant_id", "name", postgresql_nulls_not_distinct=True),)
    tenant_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(80))
    permissions: Mapped[list[str]] = mapped_column(ARRAY(String))


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id"),
        UniqueConstraint("tenant_id", "id", name="uq_membership_tenant_id"),
        CheckConstraint("status IN ('active', 'disabled')"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("roles.id"))
    status: Mapped[str] = mapped_column(default="active")
    extra_permissions: Mapped[list[str]] = mapped_column(
        ARRAY(String), default=list, server_default="{}"
    )
    manager_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("memberships.id"))
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    suspended_by: Mapped[int | None] = mapped_column(BigInteger)
    last_active_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Invitation(Base):
    __tablename__ = "invitations"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(320))
    role_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("roles.id"))
    inviter_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    crm_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), default=list, server_default="{}")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_team_tenant_id"),
        Index("uq_team_tenant_name", "tenant_id", func.lower(text("name")), unique=True),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("teams.id"))
    lead_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("memberships.id"))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TeamMember(Base):
    __tablename__ = "team_members"
    __table_args__ = (
        UniqueConstraint("team_id", "membership_id", name="uq_team_membership"),
        ForeignKeyConstraint(
            ["tenant_id", "team_id"],
            ["teams.tenant_id", "teams.id"],
            ondelete="CASCADE",
            name="fk_team_member_team",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "membership_id"],
            ["memberships.tenant_id", "memberships.id"],
            ondelete="CASCADE",
            name="fk_team_member_membership",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    team_id: Mapped[int] = mapped_column(BigInteger)
    membership_id: Mapped[int] = mapped_column(BigInteger, index=True)


class CompanyLocation(Base):
    """An office, warehouse or branch of the company, with its own GSTIN when it has one.

    `ref` numbers the company's locations from 1 and never changes, so stock held at a location
    (Operations keeps it against this number) follows it however it is renamed.
    """

    __tablename__ = "company_locations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "ref", name="uq_company_locations_ref"),
        Index(
            "uq_company_locations_name",
            "tenant_id",
            func.lower(text("name")),
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
        Index(
            "uq_company_locations_primary",
            "tenant_id",
            unique=True,
            postgresql_where=text("is_primary AND removed_at IS NULL"),
        ),
        CheckConstraint(
            "kind IN ('office', 'warehouse', 'branch')", name="ck_company_locations_kind"
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    ref: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20))
    address: Mapped[str] = mapped_column(String(400), default="")
    city: Mapped[str] = mapped_column(String(80), default="")
    # The GST state code (two digits, as a GSTIN starts), or None when not given.
    state_code: Mapped[str | None] = mapped_column(String(2))
    pincode: Mapped[str | None] = mapped_column(String(6))
    gstin: Mapped[str | None] = mapped_column(String(15))
    is_primary: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # Removed locations stay, out of every list, so their number is never given to another.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
