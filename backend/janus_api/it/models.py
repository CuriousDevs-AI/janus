from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class ITChange(Base):
    """An IT change request. The requester cannot decide it; approved changes are carried out."""

    __tablename__ = "it_changes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "number"),
        CheckConstraint("risk IN ('low', 'medium', 'high')", name="ck_it_changes_risk"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'done')", name="ck_it_changes_status"
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    number: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    risk: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10))
    requested_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    raised_on: Mapped[date] = mapped_column(Date)


class ITSoftwareRequest(Base):
    """Software someone needs. Two other people approve it, for the manager and then for IT; IT
    then provisions it. Rows copied from the saved workspace (migration 0584) have names only."""

    __tablename__ = "it_software_requests"
    __table_args__ = (
        Index("ix_it_software_requests_tenant", "tenant_id", "id"),
        CheckConstraint(
            "status IN ('pending', 'manager_approved', 'it_approved', 'provisioned', 'rejected')",
            name="ck_it_software_requests_status",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"))
    number: Mapped[str] = mapped_column(String(20))
    requester_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    requester_name: Mapped[str | None] = mapped_column(String(160))
    raised_by_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    raised_by_name: Mapped[str | None] = mapped_column(String(160))
    software: Mapped[str] = mapped_column(String(200))
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20))
    raised_on: Mapped[date] = mapped_column(Date)
    manager_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    manager_name: Mapped[str | None] = mapped_column(String(160))
    it_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    it_name: Mapped[str | None] = mapped_column(String(160))
    rejected_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    rejected_name: Mapped[str | None] = mapped_column(String(160))


class ITPolicy(Base):
    """A published IT policy. Never changed: a new version is a new policy."""

    __tablename__ = "it_policies"
    __table_args__ = (Index("ix_it_policies_tenant", "tenant_id", "id"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(20))
    effective_on: Mapped[date] = mapped_column(Date)
    body: Mapped[str] = mapped_column(Text)
    published_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    published_name: Mapped[str | None] = mapped_column(String(160))


class ITPolicyAcknowledgement(Base):
    """That a person read a policy: written only by themselves. One without `user_id` was ticked
    in the saved workspace, before the server knew who pressed it."""

    __tablename__ = "it_policy_acknowledgements"
    __table_args__ = (
        Index("ix_it_policy_acknowledgements_tenant", "tenant_id", "id"),
        UniqueConstraint("policy_id", "user_id", name="uq_it_policy_acknowledgements_person"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"))
    policy_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("it_policies.id", ondelete="CASCADE")
    )
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(160))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
