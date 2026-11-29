"""Google Sheets, Google Forms and Typeform plugins: the worker keeps signed-in accounts working.

No new tables. A Google Sheets (or Google Forms, through its sheet) connection is polled by the
worker every few minutes; a Typeform connection only needs its sign-in refreshed before it
expires. Both are found by claim_forms_family_job(), which hands out one due connection at a time
(across companies, as claim_ingest_job does) and leases it for five minutes so two workers never
poll the same sheet at once. When it is due lives in plugin_connections.config (next_run_at),
next to the poll cursor.

The worker may now, on plugin_connections only, write the refreshed sign-in, the poll cursor and
the health columns; and, like the app, store what a poll found (a receipt per row) and stamp the
endpoint's last event. Everything stays under row-level security: the worker sets the company
before it touches a row.

Revision ID: 0210
Revises: 0152
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0210"
down_revision: str = "0152"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLUGINS = "('google_sheets', 'google_forms', 'typeform')"


def upgrade() -> None:
    op.execute(f"""CREATE FUNCTION public.claim_forms_family_job()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.plugin_connections p
         SET config = jsonb_set(coalesce(p.config, '{{}}'::jsonb), '{{lease_until}}',
                                to_jsonb(now() + interval '5 minutes'))
       WHERE p.id = (
         SELECT c.id FROM public.plugin_connections c
          WHERE c.plugin IN {PLUGINS}
            AND c.status <> 'disconnected'
            AND c.config ? 'next_run_at'
            AND (c.config->>'next_run_at')::timestamptz <= now()
            AND (NOT c.config ? 'lease_until'
                 OR (c.config->>'lease_until')::timestamptz <= now())
          ORDER BY (c.config->>'next_run_at')::timestamptz, c.id
          LIMIT 1 FOR UPDATE SKIP LOCKED)
      RETURNING p.id, p.tenant_id
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.claim_forms_family_job() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_forms_family_job() TO janus_worker")
    op.execute(
        "GRANT UPDATE (config, credentials_encrypted, refresh_token_encrypted, token_expires_at,"
        " last_event_at, health_checked_at, updated_at) ON plugin_connections TO janus_worker"
    )
    op.execute("GRANT INSERT ON ingest_receipts TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE ingest_receipts_id_seq TO janus_worker")
    op.execute("GRANT UPDATE (last_event_at) ON source_connections TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE UPDATE (last_event_at) ON source_connections FROM janus_worker")
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE ingest_receipts_id_seq FROM janus_worker")
    op.execute("REVOKE INSERT ON ingest_receipts FROM janus_worker")
    op.execute(
        "REVOKE UPDATE (config, credentials_encrypted, refresh_token_encrypted, token_expires_at,"
        " last_event_at, health_checked_at, updated_at) ON plugin_connections FROM janus_worker"
    )
    op.execute("DROP FUNCTION public.claim_forms_family_job()")
