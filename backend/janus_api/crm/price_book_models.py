"""Price books and quote e-signatures (migration 0430)."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.db import Base


class CrmPriceBook(Base):
    __tablename__ = "crm_price_books"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(80))
    currency: Mapped[str] = mapped_column(String(3), default="INR", server_default="INR")
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrmPriceBookEntry(Base):
    __tablename__ = "crm_price_book_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "price_book_id"],
            ["crm_price_books.tenant_id", "crm_price_books.id"],
            ondelete="CASCADE",
            name="fk_crm_price_book_entries_book",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    price_book_id: Mapped[int] = mapped_column(BigInteger)
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("crm_products.id"))
    min_qty: Mapped[Decimal] = mapped_column(Numeric(12, 3), default=Decimal(1))
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class CrmPriceBookLink(Base):
    """The book a customer (contact) or a deal buys from."""

    __tablename__ = "crm_price_book_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "price_book_id"],
            ["crm_price_books.tenant_id", "crm_price_books.id"],
            ondelete="CASCADE",
            name="fk_crm_price_book_links_book",
        ),
    )
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    record_kind: Mapped[str] = mapped_column(String(10))
    record_id: Mapped[int] = mapped_column(BigInteger)
    price_book_id: Mapped[int] = mapped_column(BigInteger)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrmDiscountLimit(Base):
    __tablename__ = "crm_discount_limits"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    role_name: Mapped[str] = mapped_column(String(80))
    max_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    updated_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


def _quote_fk(name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", "quote_id"],
        ["crm_quotes.tenant_id", "crm_quotes.id"],
        ondelete="CASCADE",
        name=name,
    )


class CrmQuoteEsign(Base):
    """One signed quote version: the exact PDF's hash and the signed copy."""

    __tablename__ = "crm_quote_esign"
    __table_args__ = (_quote_fk("fk_crm_quote_esign_quote"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    quote_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    original_pdf_key: Mapped[str] = mapped_column(String(300))
    original_pdf_sha256: Mapped[str] = mapped_column(String(64))
    document_sha256: Mapped[str | None] = mapped_column(String(64))
    signed_pdf_key: Mapped[str | None] = mapped_column(String(300))
    signed_pdf_sha256: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrmQuoteSignature(Base):
    """A signature on a quote version. Append-only (a database trigger refuses changes)."""

    __tablename__ = "crm_quote_signatures"
    __table_args__ = (_quote_fk("fk_crm_quote_signatures_quote"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    quote_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    party: Mapped[str] = mapped_column(String(10))
    signer_name: Mapped[str] = mapped_column(String(120))
    signer_email: Mapped[str | None] = mapped_column(String(320))
    signer_title: Mapped[str | None] = mapped_column(String(120))
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    signature_key: Mapped[str] = mapped_column(String(300))
    signature_sha256: Mapped[str] = mapped_column(String(64))
    pdf_sha256: Mapped[str] = mapped_column(String(64))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(512))
    consent: Mapped[str] = mapped_column(Text, default="", server_default="")
    otp_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    signed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CrmQuoteSignOtp(Base):
    __tablename__ = "crm_quote_sign_otps"
    __table_args__ = (_quote_fk("fk_crm_quote_sign_otps_quote"),)
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    quote_id: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer)
    email: Mapped[str] = mapped_column(String(320))
    code_hash: Mapped[str] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
