"""Saved views: a person's own named filters for a CRM list, kept on the server.

A view is the filter part of a list's link (stage, owner, follow-up, sort…), saved under a name
so it opens again from any device. Each person sees only their own views; the database enforces it.

Revision ID: 0187
Revises: 0186
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0187"
down_revision: str = "0186"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OWN = "tenant_id = app_tenant() AND user_id = app_user()"


def upgrade() -> None:
    op.create_table(
        "crm_saved_views",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("list", sa.String(20), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("query", sa.String(1000), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "list IN ('leads', 'deals', 'customers', 'activities', 'quotes')",
            name="ck_crm_saved_views_list",
        ),
        sa.UniqueConstraint("tenant_id", "user_id", "list", "name", name="uq_crm_saved_views_name"),
    )
    op.execute("ALTER TABLE crm_saved_views ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_saved_views FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY own_views ON crm_saved_views USING ({OWN}) WITH CHECK ({OWN})")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_saved_views TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_saved_views_id_seq TO janus_app")


def downgrade() -> None:
    op.drop_table("crm_saved_views")
