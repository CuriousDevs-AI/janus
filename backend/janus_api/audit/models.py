from collections.abc import Mapping, Sequence
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base

# What one detail of an audit row may hold. Lists and small groups are stored as JSON and read
# back as words (audit/events.py).
type DetailValue = str | int | bool | None | Sequence[str] | Sequence[int] | Mapping[str, str | int]


class AuditLog(Base):
    __tablename__ = "audit_log"
    tenant_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("tenants.id"), index=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    action: Mapped[str]
    ip: Mapped[str | None]
    details: Mapped[dict[str, DetailValue]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
