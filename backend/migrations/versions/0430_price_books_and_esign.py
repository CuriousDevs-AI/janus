"""Price books and electronic signatures on quotes.

- crm_price_books: named price lists (Retail, Wholesale, Export USD...) with a currency, dates,
  an active flag and at most one default per company.
- crm_price_book_entries: a product's price in a book, from a minimum quantity, with dates.
- crm_price_book_links: which book a customer (contact) or a deal buys from.
- crm_discount_limits: the highest discount a role may give before the quote needs approval.
- crm_quote_items gains list_price_paise and price_book_id: the book price a line was measured
  against, so a lower unit price counts as a discount.
- crm_quote_esign: per quote version, the sha256 of the exact PDF that was signed and the signed
  copy (the PDF plus a signature page and an audit certificate).
- crm_quote_signatures: who signed (the customer, then the company), append-only.
- crm_quote_sign_otps: the email codes a customer confirms before signing (only a hash kept).

Revision ID: 0430
Revises: 0410
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0430"
down_revision: str = "0410"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "crm_price_books",
    "crm_price_book_entries",
    "crm_price_book_links",
    "crm_discount_limits",
    "crm_quote_esign",
    "crm_quote_signatures",
    "crm_quote_sign_otps",
)


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True)


def _tenant() -> sa.Column:
    return sa.Column(
        "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )


def _ts(name: str, *, default: bool = False, nullable: bool = True) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if default else None,
        nullable=nullable,
    )


def _user(name: str) -> sa.Column:
    return sa.Column(name, sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL"))


def _quote_fk(name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "quote_id"],
        ["crm_quotes.tenant_id", "crm_quotes.id"],
        ondelete="CASCADE",
        name=name,
    )


def upgrade() -> None:
    op.create_table(
        "crm_price_books",
        _id(),
        _tenant(),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="INR"),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("is_default", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("active", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("valid_from", sa.Date),
        sa.Column("valid_to", sa.Date),
        _user("created_by"),
        _ts("created_at", default=True, nullable=False),
        _ts("updated_at", default=True, nullable=False),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_crm_price_books_currency"),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from",
            name="ck_crm_price_books_dates",
        ),
        sa.UniqueConstraint("tenant_id", "name", name="uq_crm_price_books_name"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_crm_price_books_tenant_id"),
    )
    op.create_index(
        "uq_crm_price_books_default",
        "crm_price_books",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )
    op.create_table(
        "crm_price_book_entries",
        _id(),
        _tenant(),
        sa.Column("price_book_id", sa.BigInteger, nullable=False),
        sa.Column(
            "product_id",
            sa.BigInteger,
            sa.ForeignKey("crm_products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("min_qty", sa.Numeric(12, 3), nullable=False, server_default="1"),
        sa.Column("unit_price_paise", sa.BigInteger, nullable=False),
        sa.Column("valid_from", sa.Date),
        sa.Column("valid_to", sa.Date),
        sa.Column("active", sa.Boolean, nullable=False, server_default="true"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "price_book_id"],
            ["crm_price_books.tenant_id", "crm_price_books.id"],
            ondelete="CASCADE",
            name="fk_crm_price_book_entries_book",
        ),
        sa.CheckConstraint("min_qty > 0", name="ck_crm_price_book_entries_qty"),
        sa.CheckConstraint("unit_price_paise >= 0", name="ck_crm_price_book_entries_price"),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from",
            name="ck_crm_price_book_entries_dates",
        ),
        sa.UniqueConstraint(
            "price_book_id",
            "product_id",
            "min_qty",
            "valid_from",
            name="uq_crm_price_book_entries_tier",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        "ix_crm_price_book_entries_product",
        "crm_price_book_entries",
        ["tenant_id", "price_book_id", "product_id"],
    )
    op.create_table(
        "crm_price_book_links",
        _id(),
        _tenant(),
        sa.Column("record_kind", sa.String(10), nullable=False),
        sa.Column("record_id", sa.BigInteger, nullable=False),
        sa.Column("price_book_id", sa.BigInteger, nullable=False),
        _user("created_by"),
        _ts("created_at", default=True, nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "price_book_id"],
            ["crm_price_books.tenant_id", "crm_price_books.id"],
            ondelete="CASCADE",
            name="fk_crm_price_book_links_book",
        ),
        sa.CheckConstraint("record_kind IN ('contact', 'deal')", name="ck_crm_price_book_links"),
        sa.UniqueConstraint(
            "tenant_id", "record_kind", "record_id", name="uq_crm_price_book_links_record"
        ),
    )
    op.create_table(
        "crm_discount_limits",
        _id(),
        _tenant(),
        sa.Column("role_name", sa.String(80), nullable=False),
        sa.Column("max_pct", sa.Numeric(5, 2), nullable=False),
        _user("updated_by"),
        _ts("updated_at", default=True, nullable=False),
        sa.CheckConstraint("max_pct >= 0 AND max_pct <= 100", name="ck_crm_discount_limits_pct"),
        sa.UniqueConstraint("tenant_id", "role_name", name="uq_crm_discount_limits_role"),
    )
    op.add_column("crm_quote_items", sa.Column("list_price_paise", sa.BigInteger))
    op.add_column(
        "crm_quote_items",
        sa.Column(
            "price_book_id",
            sa.BigInteger,
            sa.ForeignKey(
                "crm_price_books.id", ondelete="SET NULL", name="fk_crm_quote_items_price_book"
            ),
        ),
    )
    op.create_table(
        "crm_quote_esign",
        _id(),
        _tenant(),
        sa.Column("quote_id", sa.BigInteger, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("original_pdf_key", sa.String(300), nullable=False),
        sa.Column("original_pdf_sha256", sa.String(64), nullable=False),
        sa.Column("document_sha256", sa.String(64)),
        sa.Column("signed_pdf_key", sa.String(300)),
        sa.Column("signed_pdf_sha256", sa.String(64)),
        _ts("created_at", default=True, nullable=False),
        _ts("updated_at", default=True, nullable=False),
        _quote_fk("fk_crm_quote_esign_quote"),
        sa.UniqueConstraint("tenant_id", "quote_id", "version", name="uq_crm_quote_esign_version"),
    )
    op.create_table(
        "crm_quote_signatures",
        _id(),
        _tenant(),
        sa.Column("quote_id", sa.BigInteger, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("party", sa.String(10), nullable=False),
        sa.Column("signer_name", sa.String(120), nullable=False),
        sa.Column("signer_email", sa.String(320)),
        sa.Column("signer_title", sa.String(120)),
        _user("user_id"),
        sa.Column("signature_key", sa.String(300), nullable=False),
        sa.Column("signature_sha256", sa.String(64), nullable=False),
        sa.Column("pdf_sha256", sa.String(64), nullable=False),
        sa.Column("ip", sa.String(64)),
        sa.Column("user_agent", sa.String(512)),
        sa.Column("consent", sa.Text, nullable=False, server_default=""),
        _ts("otp_verified_at"),
        _ts("signed_at", default=True, nullable=False),
        _quote_fk("fk_crm_quote_signatures_quote"),
        sa.CheckConstraint("party IN ('customer', 'company')", name="ck_crm_quote_signatures"),
        sa.UniqueConstraint(
            "tenant_id", "quote_id", "version", "party", name="uq_crm_quote_signatures_party"
        ),
    )
    op.create_table(
        "crm_quote_sign_otps",
        _id(),
        _tenant(),
        sa.Column("quote_id", sa.BigInteger, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        _ts("expires_at", nullable=False),
        _ts("verified_at"),
        _ts("used_at"),
        sa.Column("ip", sa.String(64)),
        _ts("created_at", default=True, nullable=False),
        _quote_fk("fk_crm_quote_sign_otps_quote"),
    )
    op.create_index(
        "ix_crm_quote_sign_otps_quote", "crm_quote_sign_otps", ["tenant_id", "quote_id", "id"]
    )
    # Signatures are evidence: once written they never change.
    op.execute(
        """
        CREATE FUNCTION crm_quote_signatures_frozen() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'crm_quote_signatures is append-only';
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER crm_quote_signatures_frozen BEFORE UPDATE ON crm_quote_signatures"
        " FOR EACH ROW EXECUTE FUNCTION crm_quote_signatures_frozen()"
    )

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )

    for table in (
        "crm_price_books",
        "crm_price_book_entries",
        "crm_price_book_links",
        "crm_discount_limits",
        "crm_quote_sign_otps",
    ):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON crm_quote_esign TO janus_app")
    op.execute("GRANT SELECT, INSERT ON crm_quote_signatures TO janus_app")
    # The worker reads them for exports and clean-up; it never prices or signs.
    for table in TABLES:
        op.execute(f"GRANT SELECT ON {table} TO janus_worker")
    op.execute("GRANT DELETE ON crm_quote_sign_otps TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE DELETE ON crm_quote_sign_otps FROM janus_worker")
    for table in TABLES:
        op.execute(f"REVOKE SELECT ON {table} FROM janus_worker")
    op.execute("REVOKE SELECT, INSERT ON crm_quote_signatures FROM janus_app")
    op.execute("REVOKE SELECT, INSERT, UPDATE ON crm_quote_esign FROM janus_app")
    for table in (
        "crm_price_books",
        "crm_price_book_entries",
        "crm_price_book_links",
        "crm_discount_limits",
        "crm_quote_sign_otps",
    ):
        op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON {table} FROM janus_app")
    op.execute("DROP TRIGGER crm_quote_signatures_frozen ON crm_quote_signatures")
    op.execute("DROP FUNCTION crm_quote_signatures_frozen()")
    op.drop_table("crm_quote_sign_otps")
    op.drop_table("crm_quote_signatures")
    op.drop_table("crm_quote_esign")
    op.drop_column("crm_quote_items", "price_book_id")
    op.drop_column("crm_quote_items", "list_price_paise")
    op.drop_table("crm_discount_limits")
    op.drop_table("crm_price_book_links")
    op.drop_table("crm_price_book_entries")
    op.drop_table("crm_price_books")
