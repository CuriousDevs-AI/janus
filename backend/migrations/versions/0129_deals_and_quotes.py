"""Deals and quotes: credit splits, GST on items and quotes, one invoice per quote.

- crm_deal_splits: who gets credit for a deal and how much (the shares add up to 100).
- crm_products.hsn, crm_deal_items.hsn and gst_rate, crm_quote_items.hsn: an HSN or SAC code and a
  GST slab on every line, taken from the product. Existing items take their product's rate (or 18).
- crm_quotes: the GST split (same_state, taxable, cgst, sgst, igst), when it was sent and accepted.
  Existing quotes were saved with GST 0; their figures are kept as they were (taxable = total).
- finance_invoices.quote_id: the quote an invoice was raised from; at most one invoice per quote.

Revision ID: 0129
Revises: 0128
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0129"
down_revision: str = "0128"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "crm_deal_splits",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("deal_id", sa.BigInteger, nullable=False),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("share_pct", sa.Numeric(5, 2), nullable=False),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "deal_id"],
            ["deals.tenant_id", "deals.id"],
            ondelete="CASCADE",
            name="fk_crm_deal_splits_deal",
        ),
        sa.UniqueConstraint("tenant_id", "deal_id", "user_id", name="uq_crm_deal_splits_person"),
        sa.CheckConstraint("share_pct > 0 AND share_pct <= 100", name="ck_crm_deal_splits_share"),
    )
    op.execute("ALTER TABLE crm_deal_splits ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_deal_splits FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON crm_deal_splits "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_deal_splits TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_deal_splits_id_seq TO janus_app")

    op.add_column("crm_products", sa.Column("hsn", sa.String(8)))

    op.add_column("crm_deal_items", sa.Column("hsn", sa.String(8)))
    op.add_column(
        "crm_deal_items", sa.Column("gst_rate", sa.Integer, nullable=False, server_default="18")
    )
    op.create_check_constraint(
        "ck_crm_deal_items_gst", "crm_deal_items", "gst_rate IN (0, 3, 5, 12, 18, 28)"
    )
    # Existing items take their product's slab when it is one; otherwise 18.
    op.execute(
        """
        UPDATE crm_deal_items i SET gst_rate = p.tax_pct::int, hsn = p.hsn
        FROM crm_products p
        WHERE p.id = i.product_id AND p.tax_pct IN (0, 3, 5, 12, 18, 28)
        """
    )

    op.add_column("crm_quote_items", sa.Column("hsn", sa.String(8)))

    for name, kind in (
        ("same_state", sa.Boolean),
        ("taxable", sa.Numeric(14, 2)),
        ("cgst", sa.Numeric(14, 2)),
        ("sgst", sa.Numeric(14, 2)),
        ("igst", sa.Numeric(14, 2)),
        ("sent_at", sa.DateTime(timezone=True)),
        ("accepted_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("crm_quotes", sa.Column(name, kind))
    op.execute("UPDATE crm_quotes SET taxable = total, cgst = 0, sgst = 0, igst = 0")
    for name in ("taxable", "cgst", "sgst", "igst"):
        op.alter_column("crm_quotes", name, nullable=False, server_default="0")
    # At most one accepted quote per deal.
    op.execute(
        "CREATE UNIQUE INDEX uq_crm_quotes_one_accepted ON crm_quotes (tenant_id, deal_id) "
        "WHERE status = 'accepted'"
    )

    op.add_column("finance_invoices", sa.Column("quote_id", sa.BigInteger))
    op.create_index(
        "uq_finance_invoices_quote",
        "finance_invoices",
        ["tenant_id", "quote_id"],
        unique=True,
        postgresql_where=sa.text("quote_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_finance_invoices_quote", table_name="finance_invoices")
    op.drop_column("finance_invoices", "quote_id")
    op.execute("DROP INDEX IF EXISTS uq_crm_quotes_one_accepted")
    for name in ("same_state", "taxable", "cgst", "sgst", "igst", "sent_at", "accepted_at"):
        op.drop_column("crm_quotes", name)
    op.drop_column("crm_quote_items", "hsn")
    op.drop_constraint("ck_crm_deal_items_gst", "crm_deal_items")
    op.drop_column("crm_deal_items", "gst_rate")
    op.drop_column("crm_deal_items", "hsn")
    op.drop_column("crm_products", "hsn")
    op.drop_table("crm_deal_splits")
