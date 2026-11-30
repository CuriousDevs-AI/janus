"""The public REST API (company keys) and outbound webhooks.

- developer_keys: a company's keys for /public/v1. The secret is shown once; only its SHA-256 and
  the first characters (to tell keys apart) are kept. Each key has scopes (read or write for
  leads, deals and customers), may expire, and can be revoked. It acts with the reach of the
  person who made it (acts_for), never more, and stops working when that person leaves.
- developer_key_tenant(hash): which company an active key belongs to, read before the company is
  known (SECURITY DEFINER, like api_key_tenant for lead-source keys).
- developer_key_windows: requests per key per minute (the rate limit).
- webhook_endpoints: addresses that get signed POSTs for the events chosen. The signing secret
  is kept encrypted (it has to be read back to sign). After repeated failures an endpoint is
  switched off with the reason shown.
- webhook_deliveries: one row per event per endpoint, with tries, the last HTTP code and error.
  The API and the worker both add them (an event can happen in either); the worker sends them.
- claim_webhook_deliveries(n): the worker takes up to n due deliveries of one company, pushing
  each back a few minutes so a crash retries it later.

Revision ID: 0370
Revises: 0360
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision: str = "0370"
down_revision: str = "0360"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("developer_keys", "developer_key_windows", "webhook_endpoints", "webhook_deliveries")
SCOPES = (
    "leads:read",
    "leads:write",
    "deals:read",
    "deals:write",
    "customers:read",
    "customers:write",
)


def _tenant() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )


def _created() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    allowed = ", ".join(f"'{scope}'" for scope in SCOPES)
    op.create_table(
        "developer_keys",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("scopes", ARRAY(sa.String(30)), nullable=False),
        sa.Column("acts_for", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        _created(),
        sa.CheckConstraint(
            f"cardinality(scopes) > 0 AND scopes <@ ARRAY[{allowed}]::varchar[]",
            name="ck_developer_key_scopes",
        ),
    )
    op.create_index("ix_developer_keys_tenant", "developer_keys", ["tenant_id", "id"])
    op.create_table(
        "developer_key_windows",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column(
            "key_id",
            sa.BigInteger,
            sa.ForeignKey("developer_keys.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("count", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column("url", sa.String(2000), nullable=False),
        sa.Column("description", sa.String(200), nullable=False, server_default=""),
        sa.Column("events", ARRAY(sa.String(40)), nullable=False),
        sa.Column("secret_encrypted", sa.Text, nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="active"),
        sa.Column("failure_streak", sa.Integer, nullable=False, server_default="0"),
        sa.Column("disabled_reason", sa.String(300)),
        sa.Column("disabled_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id")),
        _created(),
        sa.CheckConstraint("status IN ('active', 'disabled')", name="ck_webhook_endpoint_status"),
        sa.CheckConstraint("cardinality(events) > 0", name="ck_webhook_endpoint_events"),
    )
    op.create_index("ix_webhook_endpoints_tenant", "webhook_endpoints", ["tenant_id", "status"])
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column(
            "endpoint_id",
            sa.BigInteger,
            sa.ForeignKey("webhook_endpoints.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("event_id", sa.String(40), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("is_test", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("response_code", sa.Integer),
        sa.Column("last_error", sa.String(300)),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        _created(),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered', 'failed')", name="ck_webhook_delivery_status"
        ),
    )
    op.create_index(
        "ix_webhook_deliveries_due",
        "webhook_deliveries",
        ["next_attempt_at", "id"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_webhook_deliveries_endpoint", "webhook_deliveries", ["tenant_id", "endpoint_id", "id"]
    )
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
    op.execute("GRANT SELECT, INSERT, UPDATE ON developer_keys TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON developer_key_windows TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON webhook_endpoints TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON webhook_deliveries TO janus_app")
    op.execute("GRANT SELECT, UPDATE ON webhook_endpoints TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE ON webhook_deliveries TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE webhook_deliveries_id_seq TO janus_worker")

    op.execute(
        """CREATE FUNCTION public.developer_key_tenant(hashed_key text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT k.tenant_id FROM public.developer_keys k
      WHERE k.key_hash = hashed_key AND k.revoked_at IS NULL
        AND (k.expires_at IS NULL OR k.expires_at > now())
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.developer_key_tenant(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.developer_key_tenant(text) TO janus_app")
    op.execute(
        """CREATE FUNCTION public.claim_webhook_deliveries(max_rows integer)
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH first AS (
        SELECT d.tenant_id FROM public.webhook_deliveries d
         WHERE d.status = 'pending' AND d.next_attempt_at <= now()
         ORDER BY d.next_attempt_at, d.id LIMIT 1 FOR UPDATE SKIP LOCKED
      ), picked AS (
        SELECT d.id FROM public.webhook_deliveries d JOIN first f ON d.tenant_id = f.tenant_id
         WHERE d.status = 'pending' AND d.next_attempt_at <= now()
         ORDER BY d.next_attempt_at, d.id LIMIT max_rows FOR UPDATE OF d SKIP LOCKED
      )
      UPDATE public.webhook_deliveries w
         SET next_attempt_at = now() + interval '5 minutes'
        FROM picked p
       WHERE w.id = p.id
      RETURNING w.id, w.tenant_id
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_webhook_deliveries(integer) FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.claim_webhook_deliveries(integer) TO janus_worker"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_webhook_deliveries(integer)")
    op.execute("DROP FUNCTION IF EXISTS public.developer_key_tenant(text)")
    for table in reversed(TABLES):
        op.drop_table(table)
