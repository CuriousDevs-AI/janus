"""Mail and call pulls: IMAP, Microsoft 365 and Gmail inboxes, Exotel and Smartflo call records.

plugin_pull_state is one polling cursor per connected account (an IMAP UID, a Graph delta link, a
Gmail history id, the time of the last call record read) with when it is next due and how often it
has failed in a row, so the worker backs off instead of hammering a provider. Nothing secret is
kept here: passwords and tokens stay encrypted on plugin_connections / whatsapp_connections.

claim_plugin_pull() hands the worker one due cursor at a time across companies (locked, skipped by
other workers). The worker, which stores what it pulls through the same pipeline as a webhook,
may now add receipts, note when an endpoint last received something, and keep a sign-in fresh
(the access and refresh tokens, their expiry). app_member_for_phone() answers which active member
of the current company a phone number belongs to (the agent on a call), without the worker
reading the users table.

Revision ID: 0220
Revises: 0152
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0220"
down_revision: str = "0152"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLUGIN_COLUMNS = (
    "last_event_at, health_checked_at, credentials_encrypted, refresh_token_encrypted, "
    "token_expires_at, updated_at"
)


def upgrade() -> None:
    op.create_table(
        "plugin_pull_state",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("connection_id", sa.BigInteger, nullable=False),
        # imap | microsoft | gmail | exotel | smartflo
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("cursor", sa.dialects.postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column(
            "next_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("failures", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("last_error_code", sa.String(60)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["plugin_connections.tenant_id", "plugin_connections.id"],
            ondelete="CASCADE",
            name="fk_plugin_pull_state_connection",
        ),
        sa.UniqueConstraint("connection_id", "kind", name="uq_plugin_pull_state_connection"),
        sa.CheckConstraint(
            "kind IN ('imap', 'microsoft', 'gmail', 'exotel', 'smartflo')",
            name="ck_plugin_pull_state_kind",
        ),
    )
    op.create_index("ix_plugin_pull_state_due", "plugin_pull_state", ["next_at"])
    op.execute("ALTER TABLE plugin_pull_state ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE plugin_pull_state FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON plugin_pull_state USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON plugin_pull_state TO janus_app")
    op.execute("GRANT SELECT ON plugin_pull_state TO janus_worker")
    op.execute(
        "GRANT UPDATE (cursor, next_at, failures, last_ok_at, last_error_code) "
        "ON plugin_pull_state TO janus_worker"
    )
    op.execute(
        """CREATE FUNCTION public.claim_plugin_pull()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT p.id, p.tenant_id FROM public.plugin_pull_state p
      JOIN public.plugin_connections c ON c.id = p.connection_id AND c.tenant_id = p.tenant_id
      WHERE p.next_at <= now() AND c.status <> 'disconnected'
      ORDER BY p.next_at LIMIT 1 FOR UPDATE OF p SKIP LOCKED
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_plugin_pull() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_plugin_pull() TO janus_worker")

    op.execute(
        """CREATE FUNCTION public.app_member_for_phone(number text) RETURNS bigint
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path TO 'pg_catalog', 'public'
        AS $$
          SELECT u.id
          FROM public.users u
          JOIN public.memberships m ON m.user_id = u.id
          WHERE m.tenant_id = public.app_tenant()
            AND m.status = 'active'
            AND u.deleted_at IS NULL
            AND length(regexp_replace(coalesce(number, ''), '[^0-9]', '', 'g')) >= 10
            AND right(regexp_replace(coalesce(u.phone, ''), '[^0-9]', '', 'g'), 10)
              = right(regexp_replace(number, '[^0-9]', '', 'g'), 10)
          ORDER BY u.id
          LIMIT 1
        $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.app_member_for_phone(text) FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.app_member_for_phone(text) TO janus_worker, janus_app"
    )

    # What the worker stores when it pulls (the same pipeline a webhook goes through).
    op.execute("GRANT INSERT ON ingest_receipts TO janus_worker")
    op.execute("GRANT UPDATE (last_event_at) ON source_connections TO janus_worker")
    op.execute(f"GRANT UPDATE ({PLUGIN_COLUMNS}) ON plugin_connections TO janus_worker")
    op.execute(
        "GRANT UPDATE (access_token_encrypted, health_checked_at) "
        "ON whatsapp_connections TO janus_worker"
    )


def downgrade() -> None:
    op.execute(
        "REVOKE UPDATE (access_token_encrypted, health_checked_at) "
        "ON whatsapp_connections FROM janus_worker"
    )
    op.execute(f"REVOKE UPDATE ({PLUGIN_COLUMNS}) ON plugin_connections FROM janus_worker")
    op.execute("REVOKE UPDATE (last_event_at) ON source_connections FROM janus_worker")
    op.execute("REVOKE INSERT ON ingest_receipts FROM janus_worker")
    op.execute("DROP FUNCTION public.app_member_for_phone(text)")
    op.execute("DROP FUNCTION public.claim_plugin_pull()")
    op.drop_table("plugin_pull_state")
