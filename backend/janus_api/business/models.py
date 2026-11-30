from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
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


class BusinessWorkspace(Base):
    __tablename__ = "business_workspaces"
    __table_args__ = (
        UniqueConstraint("tenant_id", "workspace_type"),
        UniqueConstraint("tenant_id", "id"),
        Index("ix_business_workspaces_tenant_id", "tenant_id"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    workspace_type: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(String(1000), default="")
    status: Mapped[str] = mapped_column(String(20), server_default="active")
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AutomationFolder(Base):
    """A folder the company files its workflows in. Deleting it leaves its workflows unfiled."""

    __tablename__ = "automation_folders"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_automation_folders_name"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AutomationWorkflow(Base):
    __tablename__ = "automation_workflows"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    workspace_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("business_workspaces.id")
    )
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(String(1000), default="")
    folder_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("automation_folders.id", ondelete="SET NULL")
    )
    trigger: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    actions: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    status: Mapped[str] = mapped_column(String(20), server_default="draft")
    requires_approval: Mapped[bool] = mapped_column(server_default="true")
    created_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # `trigger`, `actions` and `requires_approval` above are the draft. What runs is the published
    # version `live_version` (None until the first publish), acting as `run_as_user_id`.
    live_version: Mapped[int | None] = mapped_column(Integer)
    run_as_user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    # Who is told when a run fails or the workflow pauses itself.
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    failure_streak: Mapped[int] = mapped_column(Integer, server_default="0", default=0)
    paused_reason: Mapped[str | None] = mapped_column(String(500))
    last_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AutomationWorkflowVersion(Base):
    """A workflow as it was published. Never changed; restoring one copies it to the draft."""

    __tablename__ = "automation_workflow_versions"
    __table_args__ = (
        UniqueConstraint("workflow_id", "version", name="uq_automation_workflow_versions"),
        Index("ix_automation_workflow_versions_tenant_id", "tenant_id"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    workflow_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("automation_workflows.id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column(Integer)
    trigger: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    actions: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    requires_approval: Mapped[bool] = mapped_column(server_default="false")
    run_as_user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    published_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    change_note: Mapped[str] = mapped_column(String(500), default="")


class AutomationNotice(Base):
    """An in-app notice to a workflow's owner: a run failed, or the workflow paused itself."""

    __tablename__ = "automation_notices"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    workflow_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("automation_workflows.id", ondelete="CASCADE")
    )
    execution_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("automation_executions.id")
    )
    kind: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(String(1000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AutomationExecution(Base):
    __tablename__ = "automation_executions"
    __table_args__ = (
        Index("ix_automation_executions_tenant_id", "tenant_id"),
        # The runs the worker still has to carry out.
        Index(
            "ix_automation_executions_due",
            "id",
            postgresql_where=text("status IN ('queued', 'approved')"),
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    workflow_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("automation_workflows.id"))
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    event: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    approved_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The published version this run carries out (None: a run from before versions were kept).
    version: Mapped[int | None] = mapped_column(Integer)
    # When a run waiting on a Wait step carries on.
    wake_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BusinessSettings(Base):
    """Persisted per-tenant settings by category (ai, knowledge, automation, notifications, etc.)."""

    __tablename__ = "business_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "category", name="uq_business_settings_tenant_category"),
        Index("ix_business_settings_tenant_id", "tenant_id"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    category: Mapped[str] = mapped_column(String(40))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SavedReport(Base):
    """A library report kept under the business's own name, with the period it opens on. Everyone
    in the business who can read reports sees it."""

    __tablename__ = "business_saved_reports"
    __table_args__ = (Index("ix_business_saved_reports_tenant_id", "tenant_id"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(80))
    report: Mapped[str] = mapped_column(String(40))
    period: Mapped[str] = mapped_column(String(10), default="month")
    note: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReportPins(Base):
    """The library reports one person keeps at the top, in one business."""

    __tablename__ = "business_report_pins"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    reports: Mapped[list[str]] = mapped_column(JSONB, default=list)


class ReportSchedule(Base):
    """A report emailed to members of the business on a schedule. Each recipient gets the figures
    their own role may see, read when it is sent."""

    __tablename__ = "business_report_schedules"
    __table_args__ = (Index("ix_business_report_schedules_tenant_id", "tenant_id"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    report: Mapped[str] = mapped_column(String(40))
    period: Mapped[str] = mapped_column(String(10), default="month")
    # daily, weekly (Mondays) or monthly (the 1st), at 9 in the morning in India.
    frequency: Mapped[str] = mapped_column(String(10))
    # User ids; only those still active members when it is sent receive it.
    recipients: Mapped[list[int]] = mapped_column(JSONB, default=list)
    paused: Mapped[bool] = mapped_column(default=False)
    next_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Why the last send did not reach everyone, in words for the page.
    last_problem: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BusinessExport(Base):
    """The Owner's export of all the business's records, built by the worker (migration 0240)."""

    __tablename__ = "business_exports"
    __table_args__ = (Index("ix_business_exports_tenant", "tenant_id", "id"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    # queued, running, ready, failed or expired (the file removed after 7 days).
    status: Mapped[str] = mapped_column(String(10), server_default="queued")
    requested_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    file_name: Mapped[str] = mapped_column(String(255), server_default="")
    # Where the ZIP is in the file store; never shown, never in a URL.
    storage_key: Mapped[str | None] = mapped_column(String(255))
    file_bytes: Mapped[int] = mapped_column(BigInteger, server_default="0")
    rows_done: Mapped[int] = mapped_column(BigInteger, server_default="0")
    tables_done: Mapped[int] = mapped_column(Integer, server_default="0")
    tables_total: Mapped[int] = mapped_column(Integer, server_default="0")
    downloads: Mapped[int] = mapped_column(Integer, server_default="0")
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")


class AutomationScan(Base):
    """Where the worker is in looking for records that start a time-based workflow (a quiet lead
    or deal, or a schedule's slot): one row per switched-on workflow (migration 0290)."""

    __tablename__ = "automation_scans"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    workflow_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("automation_workflows.id"))
    version: Mapped[int | None] = mapped_column(Integer)
    next_scan_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cursor: Mapped[int] = mapped_column(BigInteger, server_default="0")
    slot_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    done_slot_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AutomationTriggerMark(Base):
    """What a time-based workflow last started a run for, per record: a quiet stretch's last
    touch, or a schedule's slot. A run starts only when the mark is new."""

    __tablename__ = "automation_trigger_marks"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    workflow_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("automation_workflows.id"))
    record_kind: Mapped[str] = mapped_column(String(10))
    record_id: Mapped[int] = mapped_column(BigInteger)
    mark: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
