from datetime import date

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class SupportTicket(Base):
    """A support ticket's number, status, assignee and resolution.

    Conversations, handoffs and SLA timers stay on the screen. `external_key` is the id the screen
    gives the ticket, so a ticket made before this table existed can be sent up once.
    """

    __tablename__ = "support_tickets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "external_key", name="uq_support_tickets_key"),
        UniqueConstraint("tenant_id", "number", name="uq_support_tickets_number"),
        # The Tickets list filters by status and pages newest first.
        Index("ix_support_tickets_tenant_status", "tenant_id", "status", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "contact_id"],
            ["contacts.tenant_id", "contacts.id"],
            name="fk_support_tickets_contact",
        ),
        # An erasure finds the customer's tickets by their id (support/privacy.py).
        Index(
            "ix_support_tickets_tenant_contact",
            "tenant_id",
            "contact_id",
            postgresql_where=text("contact_id IS NOT NULL"),
        ),
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'urgent')", name="ck_support_tickets_priority"
        ),
        CheckConstraint(
            "status IN ('open', 'ai_handling', 'waiting_customer', 'escalated', 'in_progress', "
            "'resolved', 'closed')",
            name="ck_support_tickets_status",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    external_key: Mapped[str] = mapped_column(String(64))
    number: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    # The customer's name as the screen showed it when the ticket was opened, so the Tickets list
    # shows and searches it on the server, for tickets opened in any browser.
    customer: Mapped[str | None] = mapped_column(String(200))
    # The CRM customer it was opened for (migration 0573), so their erasure finds it.
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    priority: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20))
    assignee: Mapped[str | None] = mapped_column(String(64))
    resolution: Mapped[str | None] = mapped_column(String(300))
    opened_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    raised_on: Mapped[date] = mapped_column(Date)
