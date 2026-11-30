"""Company backups, restores and sandboxes (migration 0420)."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class BackupSettings(Base):
    """The schedule and the company's own archive key (encrypted with the server's key)."""

    __tablename__ = "company_backup_settings"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), unique=True)
    frequency: Mapped[str] = mapped_column(String(10), server_default="off", default="off")
    keep: Mapped[int] = mapped_column(Integer, server_default="7", default=7)
    wrapped_key: Mapped[str] = mapped_column(Text)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CompanyBackup(Base):
    __tablename__ = "company_backups"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    # manual (an Owner asked) or scheduled.
    kind: Mapped[str] = mapped_column(String(10), server_default="manual", default="manual")
    # queued, running, ready, failed, deleted (past the schedule's keep, or removed).
    status: Mapped[str] = mapped_column(String(10), server_default="queued", default="queued")
    requested_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    file_name: Mapped[str] = mapped_column(String(255), server_default="")
    storage_key: Mapped[str | None] = mapped_column(String(255))
    file_bytes: Mapped[int] = mapped_column(BigInteger, server_default="0")
    rows_done: Mapped[int] = mapped_column(BigInteger, server_default="0")
    files_done: Mapped[int] = mapped_column(Integer, server_default="0")
    tables_done: Mapped[int] = mapped_column(Integer, server_default="0")
    tables_total: Mapped[int] = mapped_column(Integer, server_default="0")
    format_version: Mapped[int] = mapped_column(Integer, server_default="1")
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}", default=dict)
    downloads: Mapped[int] = mapped_column(Integer, server_default="0")
    ticket_hash: Mapped[str | None] = mapped_column(String(64))
    ticket_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")


class DataJob(Base):
    """A restore, or a sandbox copy, reset or clear-out, done by the worker."""

    __tablename__ = "company_data_jobs"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(20))
    target_tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    backup_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("company_backups.id"))
    sample: Mapped[bool] = mapped_column(Boolean, server_default="false", default=False)
    status: Mapped[str] = mapped_column(String(10), server_default="queued", default="queued")
    requested_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    rows_done: Mapped[int] = mapped_column(BigInteger, server_default="0")
    tables_done: Mapped[int] = mapped_column(Integer, server_default="0")
    tables_total: Mapped[int] = mapped_column(Integer, server_default="0")
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}", default=dict)
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")


class Sandbox(Base):
    """tenant_id is the sandbox company; source_tenant_id the company it was copied from."""

    __tablename__ = "company_sandboxes"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), unique=True)
    source_tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    copy_mode: Mapped[str] = mapped_column(String(10), server_default="sample", default="sample")
    status: Mapped[str] = mapped_column(String(10), server_default="active", default="active")
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
