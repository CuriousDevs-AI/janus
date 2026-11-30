"""Field-level security for CRM records: per company, per role, per field, Read only or Hidden.

- crm_field_rules: one row per (company, role, field) that is not Edit. No row means Edit, so
  every field stays as it was until an admin chooses (crm/field_security.py). Built-in roles have
  no company, so the company is on the rule; a company's own role is deleted with its rules.

Revision ID: 0380
Revises: 0340
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0380"
down_revision: str = "0340"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crm_field_rules",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "role_id",
            sa.BigInteger,
            sa.ForeignKey("roles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("field", sa.String(40), nullable=False),
        sa.Column("access", sa.String(10), nullable=False),
        sa.Column("updated_by", sa.BigInteger),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("access IN ('read', 'hidden')", name="ck_crm_field_rule_access"),
        sa.UniqueConstraint("tenant_id", "role_id", "field", name="uq_crm_field_rule"),
    )
    op.create_index("ix_crm_field_rules_tenant_id", "crm_field_rules", ["tenant_id"])
    op.execute("ALTER TABLE crm_field_rules ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_field_rules FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON crm_field_rules FOR ALL "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_field_rules TO janus_app")
    # The worker reads them (nothing it sends today needs them, but a job acting for a person may).
    op.execute("GRANT SELECT ON crm_field_rules TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON crm_field_rules FROM janus_worker")
    op.execute("REVOKE SELECT, INSERT, UPDATE, DELETE ON crm_field_rules FROM janus_app")
    op.drop_table("crm_field_rules")
