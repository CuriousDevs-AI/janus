"""Plugin connections (one connected account) and routes (where its records go, per CRM)."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class PluginConnection(Base):
    """One account the company connected: an IndiaMART login, a WhatsApp number, a webhook."""

    __tablename__ = "plugin_connections"
    __table_args__ = (UniqueConstraint("tenant_id", "id", name="uq_plugin_connections_tenant_id"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    plugin: Mapped[str] = mapped_column(String(40))
    label: Mapped[str] = mapped_column(String(120))
    # connected | needs_attention | disconnected
    status: Mapped[str] = mapped_column(String(20), server_default="connected")
    credentials_encrypted: Mapped[str | None] = mapped_column(Text)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refresh_token_encrypted: Mapped[str | None] = mapped_column(Text)
    # Never secrets: page ids, sheet id, account id, poll cursor.
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(300))
    health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PluginRoute(Base):
    """One connection switched on for one workspace and CRM, with how its leads land there."""

    __tablename__ = "plugin_routes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["plugin_connections.tenant_id", "plugin_connections.id"],
            ondelete="CASCADE",
            name="fk_plugin_routes_connection",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    connection_id: Mapped[int] = mapped_column(BigInteger)
    workspace: Mapped[str] = mapped_column(String(30), server_default="crm_sales")
    # None: the company's default CRM when the lead arrives.
    crm_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("crm_workspaces.id"))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default="true")
    # None: "new". Otherwise new, contacted or qualified.
    stage: Mapped[str | None] = mapped_column(String(30))
    # crm_rule | fixed | round_robin | by_field
    owner_rule: Mapped[str] = mapped_column(String(20), server_default="crm_rule")
    # {"userId": fixed or fallback person, "members": [ids] for round-robin,
    #  "field": "city", "rules": [{"value": "Delhi", "userId": 7}]} for by_field.
    owner_rules: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    rr_cursor: Mapped[int] = mapped_column(Integer, server_default="-1")
    source_label: Mapped[str] = mapped_column(String(120), server_default="")
    field_mapping: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB)
    # [{"field": "campaign", "values": ["Diwali"]}]: every rule must match (any of its values).
    filter: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    # open_lead: a known customer's enquiry joins their open lead in this CRM; new_lead: always new.
    repeat_mode: Mapped[str] = mapped_column(String(20), server_default="new_lead")
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MetaPage(Base):
    """A Facebook Page a Meta connection reaches: its token, whether its leads come to Janus,
    which forms, and where the 90-day backfill stands (migration 0200)."""

    __tablename__ = "meta_pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "plugin_connection_id"],
            ["plugin_connections.tenant_id", "plugin_connections.id"],
            ondelete="CASCADE",
            name="fk_meta_pages_connection",
        ),
        UniqueConstraint("plugin_connection_id", "page_id", name="uq_meta_pages_page"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    plugin_connection_id: Mapped[int] = mapped_column(BigInteger)
    page_id: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200), server_default="")
    page_token_encrypted: Mapped[str] = mapped_column(Text)
    # What the person who connected may do on the Page (ADVERTISE is needed for leads).
    tasks: Mapped[list[str]] = mapped_column(ARRAY(String(30)), server_default="{}")
    ig_account_id: Mapped[str | None] = mapped_column(String(40))
    ig_username: Mapped[str | None] = mapped_column(String(100))
    leads: Mapped[bool] = mapped_column(Boolean, server_default="false")
    # Picked form ids; empty: every form on the Page.
    form_ids: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    forms: Mapped[list[dict[str, str]]] = mapped_column(JSONB, server_default="[]")
    # Per form id: {"since": unix, "after": cursor, "done": bool, "count": n}.
    backfill: Mapped[dict[str, dict[str, object]]] = mapped_column(JSONB, server_default="{}")
    # active | needs_attention | removed
    status: Mapped[str] = mapped_column(String(20), server_default="active")
    last_error: Mapped[str | None] = mapped_column(String(300))
    subscribed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
