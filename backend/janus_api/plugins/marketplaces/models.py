"""How one marketplace account's leads are arriving, and its pull cursor (migration 0190)."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class MarketplaceState(Base):
    __tablename__ = "marketplace_state"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["plugin_connections.tenant_id", "plugin_connections.id"],
            ondelete="CASCADE",
            name="fk_marketplace_state_connection",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    connection_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    provider: Mapped[str] = mapped_column(String(40))
    poll_enabled: Mapped[bool] = mapped_column(Boolean, server_default="false")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cursor: Mapped[dict[str, object]] = mapped_column(JSONB, server_default="{}")
    backfill_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failures: Mapped[int] = mapped_column(Integer, server_default="0")
    poll_problem: Mapped[str | None] = mapped_column(String(300))
    pulled: Mapped[int] = mapped_column(Integer, server_default="0")
    pull_only: Mapped[int] = mapped_column(Integer, server_default="0")
    pull_only_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pushed: Mapped[int] = mapped_column(Integer, server_default="0")
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    emails: Mapped[int] = mapped_column(Integer, server_default="0")
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unmapped: Mapped[int] = mapped_column(Integer, server_default="0")
    unmapped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
