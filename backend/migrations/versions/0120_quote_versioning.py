"""Add version tracking to quotes and create quote_versions table.

Revision ID: 0120
Revises: 0119
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0120"
down_revision: str = "0119"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("crm_quotes", sa.Column("version", sa.Integer(), server_default="1", nullable=False))
    op.add_column("crm_quotes", sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()))

    op.create_table(
        "crm_quote_versions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger(), nullable=False),
        sa.Column("quote_id", sa.BigInteger(), sa.ForeignKey("crm_quotes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("quote_id", "version", name="uq_crm_quote_versions_quote_version"),
    )


def downgrade() -> None:
    op.drop_table("crm_quote_versions")
    op.drop_column("crm_quotes", "updated_at")
    op.drop_column("crm_quotes", "version")
