"""Invoices know their customer; contacts record email marketing consent.

finance_invoices.contact_id links an invoice to the CRM customer it was raised for, so a customer's
dues are theirs alone (matching by company name let two people at the same company see each
other's invoices). Existing invoices raised from a deal are linked through that deal; the rest stay
unlinked and are still matched by name until someone links them.

contacts.email_opt_in records permission for marketing email, beside the WhatsApp one.

Revision ID: 0126
Revises: 0125
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0126"
down_revision: str = "0125"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("finance_invoices", sa.Column("contact_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_finance_invoices_contact",
        "finance_invoices",
        "contacts",
        ["contact_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_finance_invoices_tenant_contact", "finance_invoices", ["tenant_id", "contact_id"]
    )
    # Invoices raised from a CRM deal belong to that deal's customer.
    op.execute(
        """
        UPDATE finance_invoices i
        SET contact_id = l.contact_id
        FROM deals d
        JOIN leads l ON l.tenant_id = d.tenant_id AND l.id = d.lead_id
        WHERE i.contact_id IS NULL
          AND i.deal_ref ~ '^[0-9]+$'
          AND d.tenant_id = i.tenant_id
          AND d.id = i.deal_ref::bigint
        """
    )
    op.add_column(
        "contacts",
        sa.Column("email_opt_in", sa.Boolean(), nullable=False, server_default="false"),
    )


def downgrade() -> None:
    op.drop_column("contacts", "email_opt_in")
    op.drop_index("ix_finance_invoices_tenant_contact", table_name="finance_invoices")
    op.drop_constraint("fk_finance_invoices_contact", "finance_invoices", type_="foreignkey")
    op.drop_column("finance_invoices", "contact_id")
