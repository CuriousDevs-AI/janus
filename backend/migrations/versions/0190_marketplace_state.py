"""Marketplaces: IndiaMART, JustDial, TradeIndia and the email-forward portals.

marketplace_state is one row per marketplace account (a plugin connection): how its leads have
been arriving (push, pull, forwarded email), and for the pull APIs (IndiaMART's Pull API v2,
TradeIndia's My Inquiry API) the poll cursor, when the next call is due, when the provider last
answered, and any rate-limit block. The worker claims due rows with claim_marketplace_poll(),
calls the provider outside any transaction, then stores the leads through the normal pipeline
(receipts, raw events, jobs), so it may now insert receipts and note last_event_at.

Revision ID: 0190
Revises: 0152
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0190"
down_revision: str = "0174"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "marketplace_state",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("connection_id", sa.BigInteger, nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        # Pull: whether there is a key to poll with, the cursor, and when the next call is due.
        sa.Column("poll_enabled", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("cursor", sa.dialects.postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("backfill_from", sa.DateTime(timezone=True)),
        sa.Column("last_call_at", sa.DateTime(timezone=True)),
        sa.Column("last_ok_at", sa.DateTime(timezone=True)),
        sa.Column("blocked_until", sa.DateTime(timezone=True)),
        sa.Column("failures", sa.Integer, nullable=False, server_default="0"),
        sa.Column("poll_problem", sa.String(300)),
        sa.Column("pulled", sa.Integer, nullable=False, server_default="0"),
        # Leads the pull found that the push never delivered (IndiaMART turns push off after
        # 48 hours of failures; this is how Janus notices).
        sa.Column("pull_only", sa.Integer, nullable=False, server_default="0"),
        sa.Column("pull_only_at", sa.DateTime(timezone=True)),
        # Push and forwarded email.
        sa.Column("pushed", sa.Integer, nullable=False, server_default="0"),
        sa.Column("pushed_at", sa.DateTime(timezone=True)),
        sa.Column("emails", sa.Integer, nullable=False, server_default="0"),
        sa.Column("emailed_at", sa.DateTime(timezone=True)),
        sa.Column("unmapped", sa.Integer, nullable=False, server_default="0"),
        sa.Column("unmapped_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["plugin_connections.tenant_id", "plugin_connections.id"],
            ondelete="CASCADE",
            name="fk_marketplace_state_connection",
        ),
        sa.UniqueConstraint("connection_id", name="uq_marketplace_state_connection"),
    )
    op.create_index(
        "ix_marketplace_state_due",
        "marketplace_state",
        ["due_at"],
        postgresql_where=sa.text("poll_enabled"),
    )
    op.execute("ALTER TABLE marketplace_state ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE marketplace_state FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON marketplace_state USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON marketplace_state TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE marketplace_state_id_seq TO janus_app")
    op.execute("GRANT SELECT, UPDATE ON marketplace_state TO janus_worker")
    # The poller stores pulled leads the way a webhook does.
    op.execute("GRANT INSERT ON ingest_receipts TO janus_worker")
    op.execute(
        """DO $$ DECLARE seq text := pg_get_serial_sequence('ingest_receipts', 'id');
        BEGIN IF seq IS NOT NULL THEN
          EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO janus_worker', seq);
        END IF; END $$"""
    )
    op.execute("GRANT UPDATE (last_event_at) ON source_connections TO janus_worker")
    op.execute(
        "GRANT UPDATE (last_event_at, health_checked_at) ON plugin_connections TO janus_worker"
    )
    op.execute(
        """CREATE FUNCTION public.claim_marketplace_poll()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT m.id, m.tenant_id FROM public.marketplace_state m
      JOIN public.plugin_connections p ON p.id = m.connection_id AND p.tenant_id = m.tenant_id
      WHERE m.poll_enabled AND m.due_at <= now() AND p.status <> 'disconnected'
      ORDER BY m.due_at LIMIT 1 FOR UPDATE OF m SKIP LOCKED
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_marketplace_poll() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_marketplace_poll() TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_marketplace_poll()")
    op.execute(
        "REVOKE UPDATE (last_event_at, health_checked_at) ON plugin_connections FROM janus_worker"
    )
    op.execute("REVOKE UPDATE (last_event_at) ON source_connections FROM janus_worker")
    op.execute(
        """DO $$ DECLARE seq text := pg_get_serial_sequence('ingest_receipts', 'id');
        BEGIN IF seq IS NOT NULL THEN
          EXECUTE format('REVOKE USAGE, SELECT ON SEQUENCE %s FROM janus_worker', seq);
        END IF; END $$"""
    )
    op.execute("REVOKE INSERT ON ingest_receipts FROM janus_worker")
    op.drop_table("marketplace_state")
