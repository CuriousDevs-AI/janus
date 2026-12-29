"""Plug and play: Facebook account removal, template news per business account, chat alerts

- meta_accounts_of(user): Meta tells the app that a person removed it, or wants their Facebook
  data deleted, by their app-scoped id only, before RLS knows a company. This answers which
  connected accounts were signed in by that person.
- whatsapp_accounts_of(waba): Meta's template news (approved, rejected, quality) names only the
  WhatsApp Business Account, not a number. This answers which companies' numbers are on it.
- webhook_endpoints.kind: Slack and Microsoft Teams alerts are deliveries like the signed
  webhooks (same queue, retries and switch-off); the kind says how the message is written. Their
  address is itself a secret, so `url` keeps only the host and the whole address is in
  secret_encrypted.

Revision ID: 0577
Revises: 0576
"""

from alembic import op

revision = "0577"
down_revision = "0576"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION public.meta_accounts_of(person text)
        RETURNS TABLE(tenant_id bigint, plugin_connection_id bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT c.tenant_id, c.id FROM public.plugin_connections c
          WHERE c.plugin IN ('meta_lead_ads', 'messenger', 'instagram_dm')
            AND c.config->>'meta_user_id' = person
          ORDER BY c.id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.meta_accounts_of(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.meta_accounts_of(text) TO janus_app")
    op.execute(
        """
        CREATE FUNCTION public.whatsapp_accounts_of(waba text)
        RETURNS TABLE(tenant_id bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT DISTINCT w.tenant_id FROM public.whatsapp_connections w
          JOIN public.source_connections s
            ON s.tenant_id = w.tenant_id AND s.id = w.connection_id
          WHERE w.waba_id = waba AND w.provider = 'meta_es' AND s.status = 'connected'
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.whatsapp_accounts_of(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.whatsapp_accounts_of(text) TO janus_app")
    op.execute(
        "ALTER TABLE webhook_endpoints ADD COLUMN kind varchar(10) NOT NULL DEFAULT 'webhook', "
        "ADD CONSTRAINT ck_webhook_endpoint_kind CHECK (kind IN ('webhook', 'slack', 'teams'))"
    )


def downgrade() -> None:
    op.execute("DELETE FROM webhook_endpoints WHERE kind <> 'webhook'")
    op.execute("ALTER TABLE webhook_endpoints DROP COLUMN kind")
    op.execute("DROP FUNCTION IF EXISTS public.whatsapp_accounts_of(text)")
    op.execute("DROP FUNCTION IF EXISTS public.meta_accounts_of(text)")
