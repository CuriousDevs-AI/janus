"""Quote tables (migrations 0100, 0120, 0129, 0139). Money is held in paise; the rupee columns on
crm_quotes and crm_quote_items are kept in step for one release for older readers."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base
from janus_api.crm import price_book_models  # noqa: F401  (crm_price_books, for the FK)


class CrmQuote(Base):
    __tablename__ = "crm_quotes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "deal_id"],
            ["deals.tenant_id", "deals.id"],
            name="fk_crm_quotes_deal",
        ),
        UniqueConstraint("tenant_id", "number", name="uq_crm_quotes_number"),
        UniqueConstraint("tenant_id", "id", name="uq_crm_quotes_tenant_id"),
        CheckConstraint(
            "status IN ('draft', 'sent', 'accepted', 'rejected', 'expired', 'cancelled')",
            name="ck_crm_quotes_status",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    deal_id: Mapped[int] = mapped_column(BigInteger)
    number: Mapped[str] = mapped_column(String(30))
    # The revision: 1, then 2 after the first revise, and so on. The number stays the same.
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    status: Mapped[str] = mapped_column(String(20), default="draft", server_default="draft")
    title: Mapped[str] = mapped_column(String(200), default="", server_default="")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    issued_on: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text, default="", server_default="")
    terms: Mapped[str] = mapped_column(Text, default="", server_default="")
    payment_terms: Mapped[str] = mapped_column(Text, default="", server_default="")
    delivery_terms: Mapped[str] = mapped_column(Text, default="", server_default="")
    # GST: CGST + SGST within the seller's state, IGST across states. None: not decided (old).
    same_state: Mapped[bool | None] = mapped_column(Boolean)
    supply_type: Mapped[str] = mapped_column(String(20), default="b2b", server_default="b2b")
    pos_state_code: Mapped[str | None] = mapped_column(String(2))
    bill_to: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    ship_to: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    quote_discount_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    gross_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    taxable_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    cgst_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    sgst_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    igst_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    total_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # Rupee copies of the paise totals, for older readers.
    total: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0), server_default="0")
    taxable: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0), server_default="0")
    cgst: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0), server_default="0")
    sgst: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0), server_default="0")
    igst: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal(0), server_default="0")
    # Optimistic lock for edits of a draft.
    lock_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    max_discount_pct: Mapped[Decimal] = mapped_column(
        Numeric(6, 2), default=Decimal(0), server_default="0"
    )
    blended_discount_pct: Mapped[Decimal] = mapped_column(
        Numeric(6, 2), default=Decimal(0), server_default="0"
    )
    approval_state: Mapped[str] = mapped_column(
        String(12), default="not_needed", server_default="not_needed"
    )
    approval_for_hash: Mapped[str | None] = mapped_column(String(64))
    approval_requested_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    approval_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_note: Mapped[str | None] = mapped_column(Text)
    public_token_hash: Mapped[str | None] = mapped_column(String(64))
    first_viewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_viewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    view_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    link_window_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    link_gets: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    link_posts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_channel: Mapped[str | None] = mapped_column(String(12))
    sent_conversation_id: Mapped[int | None] = mapped_column(BigInteger)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_via: Mapped[str | None] = mapped_column(String(12))
    accepted_by_name: Mapped[str | None] = mapped_column(String(120))
    accepted_contact: Mapped[str | None] = mapped_column(String(320))
    acceptance_ip: Mapped[str | None] = mapped_column(String(64))
    acceptance_ua: Mapped[str | None] = mapped_column(String(512))
    accepted_version: Mapped[int | None] = mapped_column(Integer)
    accepted_doc_sha256: Mapped[str | None] = mapped_column(String(64))
    accepted_note: Mapped[str | None] = mapped_column(Text)
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decline_reason: Mapped[str | None] = mapped_column(Text)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminders_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CrmQuoteItem(Base):
    __tablename__ = "crm_quote_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "quote_id"],
            ["crm_quotes.tenant_id", "crm_quotes.id"],
            ondelete="CASCADE",
            name="fk_crm_quote_items_quote",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    quote_id: Mapped[int] = mapped_column(BigInteger)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # item: what is sold; charge: freight, packing and the like (taxed at the main supply's rate).
    kind: Mapped[str] = mapped_column(String(6), default="item", server_default="item")
    product_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("crm_products.id"))
    description: Mapped[str] = mapped_column(String(500))
    details: Mapped[str] = mapped_column(Text, default="", server_default="")
    hsn: Mapped[str | None] = mapped_column(String(8))
    unit: Mapped[str | None] = mapped_column(String(10))
    quantity: Mapped[Decimal] = mapped_column(
        Numeric(12, 3), default=Decimal(1), server_default="1"
    )
    unit_price_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    discount_kind: Mapped[str] = mapped_column(String(6), default="pct", server_default="pct")
    # A percentage (pct) or rupees off the line (amount).
    discount_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), default=Decimal(0), server_default="0"
    )
    tax_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal(0), server_default="0")
    # The price book's price for this product and quantity (migration 0430). A unit price below
    # it counts as a discount for the approval limit. None: the line was not priced from a book.
    list_price_paise: Mapped[int | None] = mapped_column(BigInteger)
    price_book_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("crm_price_books.id", ondelete="SET NULL")
    )
    gross_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # Everything off this line before tax: its own discount and its share of the quote's.
    discount_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    taxable_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    cgst_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    sgst_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    igst_paise: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # Rupee copies, for older readers.
    unit_price: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), default=Decimal(0), server_default="0"
    )
    discount_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), default=Decimal(0), server_default="0"
    )


class CrmQuoteVersion(Base):
    """One version of a quote: the frozen document as it was sent (document, sha256, PDF), or a
    snapshot of a draft that was revised before it was ever sent."""

    __tablename__ = "crm_quote_versions"
    __table_args__ = (
        UniqueConstraint("quote_id", "version", name="uq_crm_quote_versions_quote_version"),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    quote_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("crm_quotes.id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column()
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    document: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    sha256: Mapped[str | None] = mapped_column(String(64))
    pdf_key: Mapped[str | None] = mapped_column(String(300))
    issued_on: Mapped[date | None] = mapped_column(Date)
    sent_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrmQuoteEvent(Base):
    """What happened to a quote, in order. Append-only (a database trigger refuses changes)."""

    __tablename__ = "crm_quote_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "quote_id"],
            ["crm_quotes.tenant_id", "crm_quotes.id"],
            name="fk_crm_quote_events_quote",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    quote_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(30))
    channel: Mapped[str | None] = mapped_column(String(12))
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    actor_user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    actor_label: Mapped[str | None] = mapped_column(String(160))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(512))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrmQuoteSettings(Base):
    __tablename__ = "crm_quote_settings"
    id = None  # type: ignore[assignment]
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    prefix: Mapped[str] = mapped_column(String(10), default="QT", server_default="QT")
    fy_series: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    default_validity_days: Mapped[int] = mapped_column(Integer, default=15, server_default="15")
    default_terms: Mapped[str] = mapped_column(Text, default="", server_default="")
    default_payment_terms: Mapped[str] = mapped_column(Text, default="", server_default="")
    default_delivery_terms: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Above this discount a quote needs approval from someone with quotes:approve. None: never.
    approval_above_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    bank_name: Mapped[str | None] = mapped_column(String(120))
    bank_account_name: Mapped[str | None] = mapped_column(String(160))
    bank_account_number: Mapped[str | None] = mapped_column(String(34))
    bank_ifsc: Mapped[str | None] = mapped_column(String(11))
    bank_branch: Mapped[str | None] = mapped_column(String(120))
    upi_id: Mapped[str | None] = mapped_column(String(80))
    signatory_name: Mapped[str | None] = mapped_column(String(120))
    signatory_title: Mapped[str | None] = mapped_column(String(120))
    reminders_on: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    remind_days_before: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrmQuoteSeries(Base):
    __tablename__ = "crm_quote_series"
    id = None  # type: ignore[assignment]
    tenant_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    series: Mapped[str] = mapped_column(String(20), primary_key=True)
    next_value: Mapped[int] = mapped_column(Integer)
