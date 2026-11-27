"""Extend tenant for organization profile; add business_settings table.

Revision ID: 0118
Revises: 0117
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0118"
down_revision: str = "0117"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- Extend tenants for organization profile ---
    op.add_column("tenants", sa.Column("display_name", sa.String(160), server_default=""))
    op.add_column("tenants", sa.Column("legal_name", sa.String(200), server_default=""))
    op.add_column("tenants", sa.Column("logo_url", sa.String(500), server_default=""))
    op.add_column("tenants", sa.Column("website", sa.String(300), server_default=""))
    op.add_column("tenants", sa.Column("country", sa.String(80), server_default="India"))
    op.add_column("tenants", sa.Column("address", sa.String(500), server_default=""))
    op.add_column("tenants", sa.Column("default_language", sa.String(10), server_default="en"))
    op.add_column("tenants", sa.Column("date_format", sa.String(20), server_default="DD/MM/YYYY"))
    op.add_column("tenants", sa.Column("currency", sa.String(10), server_default="INR"))
    op.add_column("tenants", sa.Column("fiscal_year_start", sa.String(10), server_default="04-01"))
    op.add_column("tenants", sa.Column("contact_email", sa.String(320), server_default=""))
    op.add_column("tenants", sa.Column("contact_phone", sa.String(30), server_default=""))
    op.add_column("tenants", sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()))

    # --- Business settings: persisted per-tenant key-value config ---
    op.create_table(
        "business_settings",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("category", sa.String(40), nullable=False),
        sa.Column("settings", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "category", name="uq_business_settings_tenant_category"),
    )
    op.create_index("ix_business_settings_tenant_id", "business_settings", ["tenant_id"])

    # --- Member lifecycle: add suspended_at and suspended_by ---
    op.add_column("memberships", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("memberships", sa.Column("suspended_by", sa.BigInteger, nullable=True))
    op.add_column("memberships", sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=True))

    # RLS policies for new table
    op.execute(
        "ALTER TABLE business_settings ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "CREATE POLICY tenant_isolation ON business_settings "
        "USING (tenant_id = current_setting('app.tenant_id', true)::bigint)"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON business_settings TO janus_app"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON business_settings")
    op.execute("ALTER TABLE business_settings DISABLE ROW LEVEL SECURITY")
    op.drop_index("ix_business_settings_tenant_id")
    op.drop_table("business_settings")
    op.drop_column("memberships", "last_active_at")
    op.drop_column("memberships", "suspended_by")
    op.drop_column("memberships", "suspended_at")
    op.drop_column("tenants", "updated_at")
    op.drop_column("tenants", "contact_phone")
    op.drop_column("tenants", "contact_email")
    op.drop_column("tenants", "fiscal_year_start")
    op.drop_column("tenants", "currency")
    op.drop_column("tenants", "date_format")
    op.drop_column("tenants", "default_language")
    op.drop_column("tenants", "address")
    op.drop_column("tenants", "country")
    op.drop_column("tenants", "website")
    op.drop_column("tenants", "logo_url")
    op.drop_column("tenants", "legal_name")
    op.drop_column("tenants", "display_name")
