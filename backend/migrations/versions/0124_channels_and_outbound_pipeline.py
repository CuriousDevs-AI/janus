"""Channels module: provider adapters, outbound pipeline, template enhancements.

Adds channel_connections, template_parameters, template_status_history,
messages_outbound, suppression_list, sending_domains, whatsapp_rate_cards.
Adds parameter_format column to message_templates.
Migrates crm_email_templates rows into message_templates.
Seeds new permissions and rate-card placeholders.

Revision ID: 0124
Revises: 0123
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0124"
down_revision: str = "0123"
branch_labels = None
depends_on = None

NEW_TENANT_TABLES = (
    "channel_connections",
    "template_parameters",
    "template_status_history",
    "messages_outbound",
    "suppression_list",
    "sending_domains",
)

# Meta's price list is the same for every company, so it has no tenant_id and no tenant policy:
# companies may read it, and only migrations / operators change it.
SHARED_TABLES = ("whatsapp_rate_cards",)

NEW_PERMISSIONS = ["templates:manage", "channels:manage", "messages:send_marketing"]


def _sequences(table: str, verb: str, role: str) -> None:
    action = f"GRANT USAGE, SELECT ON SEQUENCE %I TO {role}"
    if verb == "revoke":
        action = f"REVOKE USAGE, SELECT ON SEQUENCE %I FROM {role}"
    op.execute(
        f"""DO $$ DECLARE s text; BEGIN
          FOR s IN SELECT seq.relname FROM pg_class seq
            JOIN pg_depend d ON d.objid = seq.oid AND d.deptype IN ('a', 'i')
            JOIN pg_class t ON t.oid = d.refobjid
            WHERE seq.relkind = 'S' AND t.relname = '{table}'
          LOOP EXECUTE format('{action}', s); END LOOP;
        END $$"""
    )


def upgrade() -> None:
    # --- channel_connections ---
    op.create_table(
        "channel_connections",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("waba_id", sa.String(40)),
        sa.Column("phone_number_id", sa.String(40)),
        sa.Column("display_phone", sa.String(80)),
        sa.Column("verified_name", sa.String(200)),
        sa.Column("business_token_encrypted", sa.Text),
        sa.Column("app_secret_encrypted", sa.Text),
        sa.Column("verify_token_hash", sa.String(64)),
        sa.Column("webhook_verified_at", sa.DateTime(timezone=True)),
        sa.Column("connection_mode", sa.String(20)),
        sa.Column("phone_quality", sa.String(20)),
        sa.Column("messaging_limit", sa.String(20)),
        sa.Column("sending_domain", sa.String(255)),
        sa.Column("sender_email", sa.String(255)),
        sa.Column("sender_name", sa.String(200)),
        sa.Column("smtp_config_encrypted", sa.Text),
        sa.Column("spf_verified", sa.Boolean, server_default="false", nullable=False),
        sa.Column("dkim_verified", sa.Boolean, server_default="false", nullable=False),
        sa.Column("dmarc_verified", sa.Boolean, server_default="false", nullable=False),
        sa.Column("created_by", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("channel IN ('whatsapp', 'email')", name="ck_channel_connections_channel"),
        sa.CheckConstraint(
            "provider IN ('meta_cloud', 'sandbox', 'smtp', 'ses', 'gmail_send', 'microsoft_send')",
            name="ck_channel_connections_provider",
        ),
        sa.CheckConstraint("status IN ('pending', 'active', 'suspended', 'disconnected')", name="ck_channel_connections_status"),
    )
    op.create_index("ix_channel_connections_tenant", "channel_connections", ["tenant_id"])

    # --- template_parameters ---
    op.create_table(
        "template_parameters",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("template_id", sa.BigInteger, sa.ForeignKey("message_templates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("param_name", sa.String(100), nullable=False),
        sa.Column("crm_field", sa.String(100), nullable=False),
        sa.Column("sample_value", sa.String(500), server_default="", nullable=False),
        sa.Column("fallback_value", sa.String(500), server_default="", nullable=False),
    )
    op.create_index("ix_template_parameters_template", "template_parameters", ["template_id"])

    # --- template_status_history ---
    op.create_table(
        "template_status_history",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("template_id", sa.BigInteger, sa.ForeignKey("message_templates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("old_status", sa.String(30)),
        sa.Column("new_status", sa.String(30), nullable=False),
        sa.Column("reason", sa.Text),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_template_status_history_template", "template_status_history", ["template_id"])

    # --- messages_outbound ---
    op.create_table(
        "messages_outbound",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("connection_id", sa.BigInteger, sa.ForeignKey("channel_connections.id")),
        sa.Column("template_id", sa.BigInteger, sa.ForeignKey("message_templates.id")),
        sa.Column("template_version", sa.Integer),
        sa.Column("contact_id", sa.BigInteger),
        sa.Column("recipient", sa.String(320), nullable=False),
        sa.Column("rendered_params", postgresql.JSONB),
        sa.Column("category", sa.String(50)),
        sa.Column("consent_checked", sa.Boolean, server_default="false", nullable=False),
        sa.Column("window_checked", sa.Boolean, server_default="false", nullable=False),
        sa.Column("estimated_cost", sa.Numeric(10, 4)),
        sa.Column("provider_message_id", sa.String(512)),
        sa.Column("status", sa.String(20), server_default="queued", nullable=False),
        sa.Column("error_code", sa.String(80)),
        sa.Column("source_module", sa.String(30)),
        sa.Column("source_id", sa.String(100)),
        sa.Column("idempotency_key", sa.String(128)),
        sa.Column("sender_id", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("payload", postgresql.JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("status_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("channel IN ('whatsapp', 'email')", name="ck_outbound_channel"),
        sa.CheckConstraint(
            "status IN ('queued', 'sending', 'sent', 'delivered', 'read', "
            "'failed', 'bounced', 'complained', 'unsubscribed')",
            name="ck_outbound_status",
        ),
    )
    op.create_index("ix_outbound_tenant_contact", "messages_outbound", ["tenant_id", "contact_id"])
    op.create_index("ix_outbound_tenant_status", "messages_outbound", ["tenant_id", "status"])
    op.create_index(
        "ix_outbound_queue", "messages_outbound", ["id"],
        postgresql_where=sa.text("status IN ('queued', 'sending')"),
    )

    # --- suppression_list ---
    op.create_table(
        "suppression_list",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("recipient", sa.String(320), nullable=False),
        sa.Column("contact_id", sa.BigInteger),
        sa.Column("reason", sa.String(20), nullable=False),
        sa.Column("source", sa.String(100)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("reason IN ('bounce', 'complaint', 'unsubscribe', 'manual')", name="ck_suppression_reason"),
    )
    op.create_index("ix_suppression_tenant_recipient", "suppression_list", ["tenant_id", "recipient"], unique=True)

    # --- sending_domains ---
    op.create_table(
        "sending_domains",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("domain", sa.String(255), nullable=False),
        sa.Column("spf_record", sa.Text),
        sa.Column("dkim_selector", sa.String(100)),
        sa.Column("dkim_public_key", sa.Text),
        sa.Column("dmarc_record", sa.Text),
        sa.Column("spf_verified", sa.Boolean, server_default="false", nullable=False),
        sa.Column("dkim_verified", sa.Boolean, server_default="false", nullable=False),
        sa.Column("dmarc_verified", sa.Boolean, server_default="false", nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_sending_domains_tenant", "sending_domains", ["tenant_id"])

    # --- whatsapp_rate_cards ---
    op.create_table(
        "whatsapp_rate_cards",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("category", sa.String(30), nullable=False),
        sa.Column("country_code", sa.String(5), nullable=False),
        sa.Column("cost_per_message", sa.Numeric(10, 6), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("placeholder", sa.Boolean, server_default="true", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_rate_card_lookup", "whatsapp_rate_cards", ["category", "country_code", "effective_from"])

    # --- Enhance message_templates ---
    op.add_column("message_templates", sa.Column("parameter_format", sa.String(20), server_default="positional"))
    op.add_column("message_templates", sa.Column("family_key", sa.String(512)))
    op.add_column("message_templates", sa.Column("kind", sa.String(20), server_default="template"))
    op.add_column("message_templates", sa.Column("edits_today", sa.Integer, server_default="0"))
    op.add_column("message_templates", sa.Column("edits_month", sa.Integer, server_default="0"))
    op.add_column("message_templates", sa.Column("last_edit_at", sa.DateTime(timezone=True)))

    # Set family_key for existing templates (name:language grouping)
    op.execute(
        "UPDATE message_templates SET family_key = name || ':' || language "
        "WHERE family_key IS NULL"
    )

    # Mark Instagram templates as saved_reply kind
    op.execute(
        "UPDATE message_templates SET kind = 'saved_reply' WHERE channel = 'instagram'"
    )

    # --- Migrate crm_email_templates into message_templates ---
    op.execute("""
        INSERT INTO message_templates (
            tenant_id, name, channel, category, language, description, status,
            subject, body_html, variables, created_by, created_at, updated_at,
            kind, parameter_format
        )
        SELECT
            tenant_id, name, 'email', category, 'en', '', 'active',
            subject, body_html, variables::jsonb, created_by, created_at, updated_at,
            'template', 'positional'
        FROM crm_email_templates
        WHERE active = true
        AND NOT EXISTS (
            SELECT 1 FROM message_templates mt
            WHERE mt.tenant_id = crm_email_templates.tenant_id
            AND mt.name = crm_email_templates.name
            AND mt.channel = 'email'
        )
    """)

    # --- RLS for all new tables ---
    for table in NEW_TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_access ON {table} USING (tenant_id = app_tenant()) "
            "WITH CHECK (tenant_id = app_tenant())"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO janus_app")
        _sequences(table, "grant", "janus_app")

    for table in SHARED_TABLES:
        op.execute(f"GRANT SELECT ON {table} TO janus_app, janus_worker")

    # Worker needs to send messages and update statuses
    for table in ("messages_outbound", "suppression_list"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO janus_worker")
        _sequences(table, "grant", "janus_worker")

    # --- Claim function for outbound pipeline ---
    op.execute("""
        CREATE FUNCTION public.claim_outbound_message()
        RETURNS TABLE(id bigint, tenant_id bigint) LANGUAGE sql VOLATILE
        SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        UPDATE public.messages_outbound
        SET status = 'sending'
        WHERE id = (
            SELECT id FROM public.messages_outbound
            WHERE status = 'queued'
            ORDER BY id
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )
        RETURNING id, tenant_id
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.claim_outbound_message() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_outbound_message() TO janus_worker")

    # --- Seed permissions ---
    for perm in NEW_PERMISSIONS:
        op.execute(
            f"UPDATE roles SET permissions = ARRAY(SELECT DISTINCT unnest("
            f"permissions || ARRAY['{perm}']) ORDER BY 1) "
            f"WHERE tenant_id IS NULL AND name IN ('owner', 'admin')"
        )
    # Sales managers get templates:manage and messages:send_marketing
    op.execute(
        "UPDATE roles SET permissions = ARRAY(SELECT DISTINCT unnest("
        "permissions || ARRAY['templates:manage', 'messages:send_marketing']) ORDER BY 1) "
        "WHERE tenant_id IS NULL AND name = 'manager'"
    )

    # --- Seed rate-card placeholders (update from Meta's current rate card) ---
    op.execute("""
        INSERT INTO whatsapp_rate_cards (category, country_code, cost_per_message, currency, effective_from, placeholder)
        VALUES
        ('marketing', 'IN', 0.0147, 'USD', '2025-07-01', true),
        ('utility', 'IN', 0.0042, 'USD', '2025-07-01', true),
        ('authentication', 'IN', 0.0042, 'USD', '2025-07-01', true),
        ('marketing', 'US', 0.0250, 'USD', '2025-07-01', true),
        ('utility', 'US', 0.0080, 'USD', '2025-07-01', true),
        ('authentication', 'US', 0.0135, 'USD', '2025-07-01', true),
        ('marketing', 'GB', 0.0580, 'USD', '2025-07-01', true),
        ('utility', 'GB', 0.0080, 'USD', '2025-07-01', true),
        ('authentication', 'GB', 0.0340, 'USD', '2025-07-01', true)
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_outbound_message()")

    for perm in NEW_PERMISSIONS:
        op.execute(
            f"UPDATE roles SET permissions = array_remove(permissions, '{perm}') "
            f"WHERE '{perm}' = ANY(permissions)"
        )

    op.drop_column("message_templates", "last_edit_at")
    op.drop_column("message_templates", "edits_month")
    op.drop_column("message_templates", "edits_today")
    op.drop_column("message_templates", "kind")
    op.drop_column("message_templates", "family_key")
    op.drop_column("message_templates", "parameter_format")

    for table in SHARED_TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")

    for table in reversed(NEW_TENANT_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_access ON {table}")
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
