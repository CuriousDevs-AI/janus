"""Customer chats, phase 4: several WhatsApp numbers per company, each through a provider.

- whatsapp_connections: one company may have many numbers (the one-per-company rule goes).
  provider ('meta' direct, 'meta_es' through Embedded Signup, '360dialog', 'gupshup', 'wati',
  'doubletick', 'aisensy', 'interakt'), a label ("Sales", "Support"), the company's default number,
  non-secret provider settings (provider_config; secrets stay encrypted in
  access_token_encrypted), whether replies are routed to Janus (routing_status) and Meta's health
  figures for the number.
- whatsapp_number_for_phone(phone_number_id): the app-level Meta webhook (Embedded Signup) gets
  one call for every company; this finds whose number it is without seeing other rows.

Revision ID: 0134
Revises: 0133
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0134"
down_revision: str = "0133"
branch_labels = None
depends_on = None

PROVIDERS = ("meta", "meta_es", "360dialog", "gupshup", "wati", "doubletick", "aisensy", "interakt")


def upgrade() -> None:
    op.drop_constraint("whatsapp_connections_tenant_id_key", "whatsapp_connections", type_="unique")
    for column in (
        sa.Column("provider", sa.String(20), nullable=False, server_default="meta"),
        sa.Column("label", sa.String(80), nullable=False, server_default=""),
        sa.Column("is_default", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column(
            "provider_config",
            sa.dialects.postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("routing_status", sa.String(20)),
        sa.Column("quality_rating", sa.String(20)),
        sa.Column("messaging_limit", sa.String(40)),
        sa.Column("health_checked_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ):
        op.add_column("whatsapp_connections", column)
    op.create_check_constraint(
        "ck_whatsapp_connections_provider",
        "whatsapp_connections",
        "provider IN (" + ", ".join(f"'{p}'" for p in PROVIDERS) + ")",
    )
    op.create_check_constraint(
        "ck_whatsapp_connections_routing",
        "whatsapp_connections",
        "routing_status IS NULL OR routing_status IN ('ok', 'not_routed')",
    )
    # A number taken out of use keeps its history; its source says so.
    op.drop_constraint("source_connections_status_check", "source_connections", type_="check")
    op.create_check_constraint(
        "source_connections_status_check",
        "source_connections",
        "status IN ('connected', 'available', 'disconnected')",
    )
    op.execute("UPDATE whatsapp_connections SET is_default = true")
    # The worker notes when Meta says replies are routed elsewhere (131070); nothing else.
    op.execute("GRANT UPDATE (routing_status) ON whatsapp_connections TO janus_worker")
    op.create_index(
        "uq_whatsapp_connections_default",
        "whatsapp_connections",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )
    op.execute(
        """CREATE FUNCTION public.whatsapp_number_for_phone(phone_id text)
      RETURNS TABLE(tenant_id bigint, connection_id bigint)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT w.tenant_id, w.connection_id FROM public.whatsapp_connections w
      WHERE w.phone_number_id = phone_id AND w.provider = 'meta_es'
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.whatsapp_number_for_phone(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.whatsapp_number_for_phone(text) TO janus_app")


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM whatsapp_connections GROUP BY tenant_id "
        "HAVING count(*) > 1) THEN RAISE EXCEPTION 'Remove extra WhatsApp numbers first'; "
        "END IF; END $$"
    )
    op.execute("REVOKE UPDATE (routing_status) ON whatsapp_connections FROM janus_worker")
    op.execute("UPDATE source_connections SET status = 'available' WHERE status = 'disconnected'")
    op.drop_constraint("source_connections_status_check", "source_connections", type_="check")
    op.create_check_constraint(
        "source_connections_status_check",
        "source_connections",
        "status IN ('connected', 'available')",
    )
    op.execute("DROP FUNCTION IF EXISTS public.whatsapp_number_for_phone(text)")
    op.drop_index("uq_whatsapp_connections_default", "whatsapp_connections")
    op.drop_constraint("ck_whatsapp_connections_routing", "whatsapp_connections", type_="check")
    op.drop_constraint("ck_whatsapp_connections_provider", "whatsapp_connections", type_="check")
    for column in (
        "created_at",
        "health_checked_at",
        "messaging_limit",
        "quality_rating",
        "routing_status",
        "provider_config",
        "is_default",
        "label",
        "provider",
    ):
        op.drop_column("whatsapp_connections", column)
    op.create_unique_constraint(
        "whatsapp_connections_tenant_id_key", "whatsapp_connections", ["tenant_id"]
    )
