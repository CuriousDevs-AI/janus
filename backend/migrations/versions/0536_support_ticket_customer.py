"""Support tickets keep their customer's name, and the list's filter has an index

The Tickets list is paged, searched and filtered on the server. The customer was kept only in the
browser that opened the ticket, so the server could neither show nor search it; a ticket now keeps
the customer's name. The list filters by status within a company and pages newest first.
"""

import sqlalchemy as sa
from alembic import op

revision = "0536"
down_revision = "0535"


def upgrade() -> None:
    op.add_column("support_tickets", sa.Column("customer", sa.String(200), nullable=True))
    op.create_index(
        "ix_support_tickets_tenant_status", "support_tickets", ["tenant_id", "status", "id"]
    )


def downgrade() -> None:
    op.drop_index("ix_support_tickets_tenant_status", table_name="support_tickets")
    op.drop_column("support_tickets", "customer")
