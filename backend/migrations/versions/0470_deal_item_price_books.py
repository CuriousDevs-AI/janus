"""Deal pricing lines remember the price book price they were measured against.

crm_deal_items gains list_price_paise and price_book_id, like crm_quote_items (0430): the book
price for the line's product and quantity when it was priced, so a lower unit price counts as a
discount against the deal owner's discount limit, and the Pricing tab can say which book priced it.
No new table and no new grants: the columns follow the table's existing grants and row security.

Revision ID: 0470
Revises: 0450
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0470"
down_revision: str = "0450"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("crm_deal_items", sa.Column("list_price_paise", sa.BigInteger))
    op.add_column(
        "crm_deal_items",
        sa.Column(
            "price_book_id",
            sa.BigInteger,
            sa.ForeignKey(
                "crm_price_books.id", ondelete="SET NULL", name="fk_crm_deal_items_price_book"
            ),
        ),
    )
    op.create_check_constraint(
        "ck_crm_deal_items_list_price",
        "crm_deal_items",
        "list_price_paise IS NULL OR list_price_paise >= 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_crm_deal_items_list_price", "crm_deal_items", type_="check")
    op.drop_column("crm_deal_items", "price_book_id")
    op.drop_column("crm_deal_items", "list_price_paise")
