"""Index finance invoices by CRM deal

The New invoice dialog looks up the invoices already raised against the deals it offers, so
finance sees a deal is billed before raising it again.
"""

from alembic import op

revision = "0532"
down_revision = "0531"


def upgrade() -> None:
    op.create_index("ix_finance_invoices_deal_ref", "finance_invoices", ["tenant_id", "deal_ref"])


def downgrade() -> None:
    op.drop_index("ix_finance_invoices_deal_ref", table_name="finance_invoices")
