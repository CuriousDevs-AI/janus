"""The guided importer's tables (migration 0230)."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class DataImport(Base):
    """One import: a file, or a pull from another CRM, with its parts (one per object)."""

    __tablename__ = "data_imports"
    __table_args__ = (UniqueConstraint("tenant_id", "id", name="uq_data_imports_tenant_id"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    system: Mapped[str] = mapped_column(String(30))
    origin: Mapped[str] = mapped_column(String(10), server_default="file")
    connection_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("plugin_connections.id")
    )
    crm_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("crm_workspaces.id"))
    status: Mapped[str] = mapped_column(String(24), server_default="analysing")
    file_name: Mapped[str] = mapped_column(String(255), server_default="")
    file_bytes: Mapped[int] = mapped_column(BigInteger, server_default="0")
    # [{"object", "headers", "chunks", "rows", "sample", "mapping", "detected", ...}]
    parts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default="[]")
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    preview: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    counts: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    cursor: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    rows_total: Mapped[int] = mapped_column(Integer, server_default="0")
    rows_done: Mapped[int] = mapped_column(Integer, server_default="0")
    error: Mapped[str | None] = mapped_column(String(500))
    receipt_connection_id: Mapped[int | None] = mapped_column(BigInteger)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    undo_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    undone_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")


class DataImportIssue(Base):
    """A row that failed, was skipped, or came in with a warning."""

    __tablename__ = "data_import_issues"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "import_id"],
            ["data_imports.tenant_id", "data_imports.id"],
            ondelete="CASCADE",
            name="fk_data_import_issues_import",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    import_id: Mapped[int] = mapped_column(BigInteger)
    phase: Mapped[str] = mapped_column(String(10))
    part: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    row_number: Mapped[int] = mapped_column(Integer)
    severity: Mapped[str] = mapped_column(String(10))
    message: Mapped[str] = mapped_column(String(300))
    row: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")


class DataImportLink(Base):
    """A record an import created (undo deletes it) or filled in (undo puts the old value back)."""

    __tablename__ = "data_import_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "import_id"],
            ["data_imports.tenant_id", "data_imports.id"],
            ondelete="CASCADE",
            name="fk_data_import_links_import",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    import_id: Mapped[int] = mapped_column(BigInteger)
    system: Mapped[str] = mapped_column(String(30))
    object: Mapped[str] = mapped_column(String(20))
    external_id: Mapped[str | None] = mapped_column(String(120))
    record_table: Mapped[str] = mapped_column(String(30))
    record_id: Mapped[int] = mapped_column(BigInteger)
    created: Mapped[bool] = mapped_column(Boolean, server_default="true")
    filled: Mapped[dict[str, list[Any]] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DataImportTemplate(Base):
    """A company's saved column mapping for one old system and object."""

    __tablename__ = "data_import_templates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "system", "object", name="uq_data_import_templates"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    system: Mapped[str] = mapped_column(String(30))
    object: Mapped[str] = mapped_column(String(20))
    mapping: Mapped[dict[str, str]] = mapped_column(JSONB, server_default="{}")
    stage_map: Mapped[dict[str, str]] = mapped_column(JSONB, server_default="{}")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ImportOAuthState(Base):
    """One "Sign in with Zoho / HubSpot" round trip: the state Janus sent, hashed."""

    __tablename__ = "import_oauth_states"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    provider: Mapped[str] = mapped_column(String(20))
    state_hash: Mapped[str] = mapped_column(String(64), unique=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
