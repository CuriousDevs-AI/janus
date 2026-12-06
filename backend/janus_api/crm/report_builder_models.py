"""Saved builder reports (CRM & Sales → Reports) and who pinned which to the CRM Overview.

A saved report keeps only its definition (crm/report_builder.Spec), never figures: whoever opens
it, or receives it by email, sees the figures their own role may see at that moment.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class BuilderReport(Base):
    __tablename__ = "crm_reports"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(500), default="", server_default="")
    folder: Mapped[str] = mapped_column(String(60), default="", server_default="")
    # private (the owner only), team (the owner's teams and the people over them) or company.
    visibility: Mapped[str] = mapped_column(String(10), default="private")
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # Emailed daily, weekly (Mondays) or monthly (the 1st) at 9 in the morning in India.
    schedule_frequency: Mapped[str | None] = mapped_column(String(10))
    schedule_recipients: Mapped[list[int]] = mapped_column(JSONB, default=list)
    # What each emailed copy carries as a file: none, csv, pdf or both (built per recipient).
    schedule_attach: Mapped[str] = mapped_column(String(4), default="none", server_default="none")
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_problem: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BuilderReportPin(Base):
    __tablename__ = "crm_report_pins"
    __table_args__ = (UniqueConstraint("user_id", "report_id", name="uq_crm_report_pins"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    report_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("crm_reports.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
