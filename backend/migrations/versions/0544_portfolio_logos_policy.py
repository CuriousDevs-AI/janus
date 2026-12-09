"""A company sees and changes its own Portfolio logo

0121 forced row-level security on portfolio_logos, but no migration gave it a policy, so every row
was hidden and every upload refused, even to the company's own Owner.
"""

from alembic import op

revision = "0544"
down_revision = "0543"


def upgrade() -> None:
    op.execute(
        "CREATE POLICY tenant_access ON portfolio_logos USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_access ON portfolio_logos")
