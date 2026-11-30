"""The Owner's export of all the business's records, made in the worker instead of the request.

business_exports  one export: who asked, where it stands (queued, running, ready, failed,
                  expired), how far it got, the ZIP's size and where it is stored (the same file
                  store CRM attachments and imports use), and when the file is removed (7 days).

At most one export per company is queued or running at a time (a partial unique index, so two
quick clicks or two Owners can never start two). claim_business_export() hands the worker the next
one; expire_business_exports() marks the ready ones past their date expired and returns their
files for the worker to delete.

The worker reads every table the export covers. Earlier migrations already let it read most of
them; this one grants SELECT on the rest and, on downgrade, revokes only those.

Revision ID: 0240
Revises: 0187
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0240"
down_revision: str = "0187"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Export tables the worker could not read before this migration (checked at 0187).
WORKER_READS = (
    "company_rules",
    "customer_calls",
    "finance_budget_lines",
    "finance_budget_movements",
    "finance_history_months",
    "finance_invoice_lines",
    "hr_payslips",
    "ops_count_lines",
    "ops_counts",
    "ops_dispatch_lines",
    "ops_po_lines",
    "ops_purchase_orders",
    "ops_returns",
    "ops_transfers",
    "portfolio_knowledge",
    "project_allocations",
    "project_timesheets",
    "workspace_state",
)
STATUSES = "'queued', 'running', 'ready', 'failed', 'expired'"


def upgrade() -> None:
    op.create_table(
        "business_exports",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(10), nullable=False, server_default="queued"),
        sa.Column("requested_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("file_name", sa.String(255), nullable=False, server_default=""),
        # Where the ZIP is in the file store. Never shown to anyone, never in a URL.
        sa.Column("storage_key", sa.String(255)),
        sa.Column("file_bytes", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("rows_done", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("tables_done", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tables_total", sa.Integer, nullable=False, server_default="0"),
        sa.Column("downloads", sa.Integer, nullable=False, server_default="0"),
        sa.Column("error", sa.String(500)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.CheckConstraint(f"status IN ({STATUSES})", name="ck_business_exports_status"),
    )
    op.create_index("ix_business_exports_tenant", "business_exports", ["tenant_id", "id"])
    op.create_index(
        "uq_business_exports_one_active",
        "business_exports",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index(
        "ix_business_exports_expiry",
        "business_exports",
        ["expires_at"],
        postgresql_where=sa.text("status = 'ready'"),
    )
    op.execute("ALTER TABLE business_exports ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE business_exports FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON business_exports USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON business_exports TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE business_exports_id_seq TO janus_app")
    op.execute("GRANT SELECT, UPDATE ON business_exports TO janus_worker")
    for table in WORKER_READS:
        op.execute(f"GRANT SELECT ON {table} TO janus_worker")

    # The next export to build: a queued one, or a running one whose worker stopped (no word for
    # 15 minutes). The worker gives up after three tries.
    op.execute(
        """CREATE FUNCTION public.claim_business_export()
      RETURNS TABLE(id bigint, tenant_id bigint, attempts smallint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.business_exports e
         SET status = 'running', attempts = e.attempts + 1, claimed_at = now(),
             started_at = coalesce(e.started_at, now())
       WHERE e.id = (
         SELECT x.id FROM public.business_exports x
          WHERE x.status = 'queued'
             OR (x.status = 'running' AND x.claimed_at < now() - interval '15 minutes')
          ORDER BY x.id LIMIT 1 FOR UPDATE SKIP LOCKED)
      RETURNING e.id, e.tenant_id, e.attempts
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_business_export() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_business_export() TO janus_worker")

    # Ready exports past their date: marked expired, their files handed back to be deleted.
    op.execute(
        """CREATE FUNCTION public.expire_business_exports()
      RETURNS TABLE(id bigint, tenant_id bigint, storage_key varchar)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.business_exports e
         SET status = 'expired'
       WHERE e.id IN (
         SELECT x.id FROM public.business_exports x
          WHERE x.status = 'ready' AND x.expires_at <= now()
          ORDER BY x.expires_at LIMIT 50 FOR UPDATE SKIP LOCKED)
      RETURNING e.id, e.tenant_id, e.storage_key
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.expire_business_exports() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.expire_business_exports() TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.expire_business_exports()")
    op.execute("DROP FUNCTION IF EXISTS public.claim_business_export()")
    for table in WORKER_READS:
        op.execute(f"REVOKE SELECT ON {table} FROM janus_worker")
    op.drop_table("business_exports")
