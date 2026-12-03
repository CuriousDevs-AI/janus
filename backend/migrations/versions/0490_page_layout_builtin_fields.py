"""Page layouts arrange built-in fields too.

crm_page_layouts   `hidden`: the built-in fields ("bi:<key>") an admin took off the lead, deal or
                   customer page and its edit form. Built-in fields placed into sections are
                   kept in `sections` with the custom fields. An empty list hides nothing, so
                   saved layouts stay as they were.

No new table: the existing grants and RLS policy cover the new column.

Revision ID: 0490
Revises: 0480
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0490"
down_revision: str = "0480"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "crm_page_layouts",
        sa.Column("hidden", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("crm_page_layouts", "hidden")
