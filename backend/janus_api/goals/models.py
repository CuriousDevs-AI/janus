"""Goals: a single model for every target across modules.

Replaces crm_sales_targets (rep/team monthly) and portfolio_targets (company metrics).
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base

METRICS = ("bookings", "deals_won", "new_leads", "collections", "activities")
SUBJECT_KINDS = ("company", "workspace", "team", "person")
ALLOCATION_METHODS = ("manual", "top_down_split", "bottom_up_sum")


class Goal(Base):
    __tablename__ = "goals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "metric",
            "subject_kind",
            "subject_id",
            "period_key",
            name="uq_goal_subject_period",
        ),
        Index("ix_goals_tenant_period", "tenant_id", "period_key"),
        Index("ix_goals_tenant_subject", "tenant_id", "subject_kind", "subject_id"),
        CheckConstraint(
            "subject_kind IN ('company', 'workspace', 'team', 'person')",
            name="ck_goal_subject_kind",
        ),
        CheckConstraint("amount >= 0", name="ck_goal_amount_nonneg"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    metric: Mapped[str] = mapped_column(String(30))
    subject_kind: Mapped[str] = mapped_column(String(20))
    subject_id: Mapped[int | None] = mapped_column(BigInteger)
    period_key: Mapped[str] = mapped_column(String(20))
    amount: Mapped[Decimal] = mapped_column(Numeric(16, 2))
    allocation: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    set_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
