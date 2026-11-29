"""Meta plugins: Lead Ads Pages, and Messenger / Instagram Direct as chat channels.

- meta_pages: each Facebook Page a Meta connection (plugin_connections, plugin meta_lead_ads)
  can reach, with its Page token (encrypted), whether its Instant Form leads come to Janus, the
  forms picked (none picked: every form) and where the 90-day backfill stands per form. A Page
  may be connected in several group companies; each gets its own copy of every lead.
- meta_lead_pages(page_id): Meta's app-level leadgen webhook names only the Page, before RLS
  knows the company; this answers which companies' connections take that Page's leads.
- Messenger and Instagram are chat channels beside WhatsApp and email in whatsapp_connections
  (channel = provider = 'messenger' | 'instagram'; phone_number_id holds 'fb:<page id>' or
  'ig:<instagram account id>' so the one unique key still means one owner per account), and a
  chat remembers the customer's id on that channel (whatsapp_conversations.external_id: a Page-
  scoped or Instagram-scoped id; there is no phone number to find them by).
- meta_chat_account(account): the app-level messaging webhook names the Page or Instagram
  account; this answers which company's channel it is.
- claim_meta_check(): the worker checks each Meta connection's sign-in about twice a day (Meta
  can revoke it at any time) and notes the result on the connection.

Revision ID: 0200
Revises: 0152
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0200"
down_revision: str = "0152"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_PROVIDERS = (
    "meta",
    "meta_es",
    "360dialog",
    "gupshup",
    "wati",
    "doubletick",
    "aisensy",
    "interakt",
    "email",
)


def _providers(values: tuple[str, ...]) -> None:
    op.drop_constraint("ck_whatsapp_connections_provider", "whatsapp_connections", type_="check")
    op.create_check_constraint(
        "ck_whatsapp_connections_provider",
        "whatsapp_connections",
        "provider IN (" + ", ".join(f"'{p}'" for p in values) + ")",
    )


def upgrade() -> None:
    op.create_table(
        "meta_pages",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("plugin_connection_id", sa.BigInteger, nullable=False),
        sa.Column("page_id", sa.String(40), nullable=False),
        sa.Column("name", sa.String(200), nullable=False, server_default=""),
        sa.Column("page_token_encrypted", sa.Text, nullable=False),
        # What the person who connected may do on the Page (ADVERTISE is needed for leads).
        sa.Column(
            "tasks",
            sa.dialects.postgresql.ARRAY(sa.String(30)),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("ig_account_id", sa.String(40)),
        sa.Column("ig_username", sa.String(100)),
        sa.Column("leads", sa.Boolean, nullable=False, server_default=sa.false()),
        # Form ids picked for this Page; empty: every form.
        sa.Column("form_ids", sa.dialects.postgresql.JSONB, nullable=False, server_default="[]"),
        # The Page's forms as Meta last listed them: [{"id", "name", "status"}].
        sa.Column("forms", sa.dialects.postgresql.JSONB, nullable=False, server_default="[]"),
        # Per form: {"since": unix, "after": cursor, "done": bool, "count": n}.
        sa.Column("backfill", sa.dialects.postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("last_error", sa.String(300)),
        sa.Column("subscribed_at", sa.DateTime(timezone=True)),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "plugin_connection_id"],
            ["plugin_connections.tenant_id", "plugin_connections.id"],
            ondelete="CASCADE",
            name="fk_meta_pages_connection",
        ),
        sa.UniqueConstraint("plugin_connection_id", "page_id", name="uq_meta_pages_page"),
        sa.CheckConstraint("page_id ~ '^[0-9]{1,40}$'", name="ck_meta_pages_page_id"),
        sa.CheckConstraint(
            "status IN ('active', 'needs_attention', 'removed')", name="ck_meta_pages_status"
        ),
    )
    op.create_index("ix_meta_pages_page", "meta_pages", ["page_id"])
    op.create_index("ix_meta_pages_tenant", "meta_pages", ["tenant_id", "plugin_connection_id"])
    op.execute("ALTER TABLE meta_pages ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE meta_pages FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON meta_pages USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON meta_pages TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE meta_pages_id_seq TO janus_app")
    # The worker reads the Page token to fetch a lead and notes when a Page loses access.
    op.execute("GRANT SELECT ON meta_pages TO janus_worker")
    op.execute(
        "GRANT UPDATE (status, last_error, checked_at, subscribed_at) ON meta_pages TO janus_worker"
    )
    op.execute("GRANT UPDATE (health_checked_at) ON plugin_connections TO janus_worker")

    op.execute(
        """
        CREATE FUNCTION public.meta_lead_pages(page text)
        RETURNS TABLE(tenant_id bigint, plugin_connection_id bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT p.tenant_id, p.plugin_connection_id FROM public.meta_pages p
          JOIN public.plugin_connections c
            ON c.tenant_id = p.tenant_id AND c.id = p.plugin_connection_id
          WHERE p.page_id = page AND p.leads AND p.status <> 'removed'
            AND c.status <> 'disconnected'
          ORDER BY p.id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.meta_lead_pages(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.meta_lead_pages(text) TO janus_app")

    op.execute(
        """
        CREATE FUNCTION public.claim_meta_check()
        RETURNS TABLE(tenant_id bigint, id bigint)
        LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          UPDATE public.plugin_connections c SET health_checked_at = now()
          WHERE c.id = (
            SELECT p.id FROM public.plugin_connections p
            WHERE p.plugin IN ('meta_lead_ads', 'messenger', 'instagram_dm')
              AND p.status <> 'disconnected'
              AND (p.health_checked_at IS NULL OR p.health_checked_at < now() - interval '12 hours')
            ORDER BY p.health_checked_at NULLS FIRST, p.id
            LIMIT 1 FOR UPDATE SKIP LOCKED
          )
          RETURNING c.tenant_id, c.id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_meta_check() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_meta_check() TO janus_worker")

    # Messenger and Instagram Direct as chat channels.
    _providers((*OLD_PROVIDERS, "messenger", "instagram"))
    op.drop_constraint("ck_whatsapp_connections_channel", "whatsapp_connections", type_="check")
    op.create_check_constraint(
        "ck_whatsapp_connections_channel",
        "whatsapp_connections",
        "channel IN ('whatsapp', 'email', 'messenger', 'instagram') "
        "AND (channel = 'email') = (provider = 'email') "
        "AND (channel IN ('messenger', 'instagram')) = (provider IN ('messenger', 'instagram')) "
        "AND (channel NOT IN ('messenger', 'instagram') OR channel = provider)",
    )
    op.add_column("whatsapp_conversations", sa.Column("external_id", sa.String(64)))
    op.execute(
        "CREATE UNIQUE INDEX uq_whatsapp_conversations_external ON whatsapp_conversations "
        "(connection_id, external_id) WHERE external_id IS NOT NULL"
    )
    op.execute(
        """
        CREATE FUNCTION public.meta_chat_account(account text)
        RETURNS TABLE(tenant_id bigint, connection_id bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT w.tenant_id, w.connection_id FROM public.whatsapp_connections w
          WHERE w.phone_number_id = account AND w.provider IN ('messenger', 'instagram')
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.meta_chat_account(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.meta_chat_account(text) TO janus_app")
    # Meta subscribes an app to a Page once, whichever company asked: before Janus changes or
    # drops that subscription it asks whether any company still takes the Page's leads or chats
    # (answers only yes/no, never whose).
    op.execute(
        """
        CREATE FUNCTION public.meta_page_uses(page text)
        RETURNS TABLE(leads boolean, chats boolean)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT
            EXISTS (
              SELECT 1 FROM public.meta_pages p JOIN public.plugin_connections c
                ON c.tenant_id = p.tenant_id AND c.id = p.plugin_connection_id
              WHERE p.page_id = page AND p.leads AND p.status <> 'removed'
                AND c.status <> 'disconnected'),
            EXISTS (
              SELECT 1 FROM public.whatsapp_connections w JOIN public.source_connections s
                ON s.tenant_id = w.tenant_id AND s.id = w.connection_id
              WHERE w.waba_id = page AND w.provider IN ('messenger', 'instagram')
                AND s.status = 'connected')
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.meta_page_uses(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.meta_page_uses(text) TO janus_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.meta_page_uses(text)")
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM whatsapp_connections "
        "WHERE channel IN ('messenger', 'instagram')) "
        "THEN RAISE EXCEPTION 'Remove Messenger and Instagram accounts first'; END IF; END $$"
    )
    op.execute("DROP FUNCTION IF EXISTS public.meta_chat_account(text)")
    op.execute("DROP INDEX IF EXISTS uq_whatsapp_conversations_external")
    op.drop_column("whatsapp_conversations", "external_id")
    op.drop_constraint("ck_whatsapp_connections_channel", "whatsapp_connections", type_="check")
    op.create_check_constraint(
        "ck_whatsapp_connections_channel",
        "whatsapp_connections",
        "channel IN ('whatsapp', 'email') AND (channel = 'email') = (provider = 'email')",
    )
    _providers(OLD_PROVIDERS)
    op.execute("DROP FUNCTION IF EXISTS public.claim_meta_check()")
    op.execute("DROP FUNCTION IF EXISTS public.meta_lead_pages(text)")
    op.execute("REVOKE UPDATE (health_checked_at) ON plugin_connections FROM janus_worker")
    op.drop_table("meta_pages")
