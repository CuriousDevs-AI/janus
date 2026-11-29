"""Sequences: a series of WhatsApp, email, call and task steps a lead goes through (migration
0138). Steps are versioned so people already enrolled finish the version they started on."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base

STATUSES = ("draft", "active", "paused", "archived")
STEP_KINDS = ("whatsapp", "email", "call", "task")
ENROLLMENT_STATUSES = ("active", "paused", "completed", "stopped", "failed")


class Sequence(Base):
    __tablename__ = "crm_sequences"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'active', 'paused', 'archived')", name="ck_crm_sequences_status"
        ),
        CheckConstraint("visibility IN ('private', 'company')", name="ck_crm_sequences_visibility"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="draft", server_default="draft")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    visibility: Mapped[str] = mapped_column(String(10), default="company", server_default="company")
    crm_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("crm_workspaces.id"))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SequenceStep(Base):
    __tablename__ = "crm_sequence_steps"
    __table_args__ = (
        UniqueConstraint("sequence_id", "version", "position", name="uq_crm_sequence_steps"),
        CheckConstraint(
            "kind IN ('email', 'whatsapp', 'call', 'task')", name="ck_crm_sequence_steps_kind"
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    sequence_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("crm_sequences.id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20))
    # Wait after the previous step (or after enrolment for the first), counted in working days
    # when the sequence says so, then moved into the send window.
    delay_minutes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    template_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("message_templates.id", ondelete="SET NULL")
    )
    # WhatsApp: text (sent inside the 24-hour window), parameters (one variable per {{n}}).
    # Email: subject override, threaded. Call/task: subject, instructions, priority,
    # dueInHours, waitForCompletion.
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SequenceEnrollment(Base):
    __tablename__ = "crm_sequence_enrollments"
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    sequence_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("crm_sequences.id"))
    sequence_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    lead_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("leads.id"))
    contact_id: Mapped[int] = mapped_column(BigInteger)
    crm_id: Mapped[int | None] = mapped_column(BigInteger)
    # Who the messages go out as and who gets the call tasks.
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    current_step: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    stop_reason: Mapped[str | None] = mapped_column(String(30))
    pause_reason: Mapped[str | None] = mapped_column(String(60))
    source: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    lead_stage: Mapped[str | None] = mapped_column(String(30))
    # The newest customer message when they were enrolled; a later one is a reply.
    last_inbound_id: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    wait_activity_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("crm_activities.id", ondelete="SET NULL")
    )
    enrolled_by: Mapped[int] = mapped_column(BigInteger)
    enrolled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    next_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SequenceStepExecution(Base):
    __tablename__ = "crm_sequence_step_executions"
    __table_args__ = (
        UniqueConstraint("enrollment_id", "step_index", name="uq_step_exec_enrollment_step"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, index=True)
    enrollment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("crm_sequence_enrollments.id", ondelete="CASCADE")
    )
    step_index: Mapped[int] = mapped_column(Integer)
    step_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("crm_sequence_steps.id", ondelete="SET NULL")
    )
    kind: Mapped[str | None] = mapped_column(String(20))
    # sent (queued to the chat outbox), failed, skipped, task_open, task_done.
    status: Mapped[str] = mapped_column(String(20))
    message_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("whatsapp_messages.id", ondelete="SET NULL")
    )
    activity_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("crm_activities.id", ondelete="SET NULL")
    )
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error: Mapped[str | None] = mapped_column(String(500))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
