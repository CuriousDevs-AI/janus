"""How long each company keeps its audit trail: 1, 2 or 7 years (7 by default).

The app can never delete from the trail (0002 revoked it). Removing what is older than the company
keeps goes through two database functions instead: one for the company the request works for (when
its Owner shortens the period), one for the worker's daily pass over every company. Neither can
remove anything less than a year old.

An index on (tenant_id, created_at) serves the date filters and the purge.

Revision ID: 0172
Revises: 0171
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0172"
down_revision: str = "0171"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("audit_retention_years", sa.SmallInteger, nullable=False, server_default="7"),
    )
    op.create_check_constraint(
        "ck_tenants_audit_retention_years", "tenants", "audit_retention_years IN (1, 2, 7)"
    )
    op.create_index("ix_audit_log_tenant_created", "audit_log", ["tenant_id", "created_at"])
    op.execute(
        """CREATE FUNCTION public.purge_audit_log() RETURNS integer
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH gone AS (
        DELETE FROM public.audit_log a USING public.tenants t
        WHERE t.id = public.app_tenant() AND a.tenant_id = t.id
          AND a.created_at < now() - make_interval(years => greatest(t.audit_retention_years, 1))
        RETURNING 1)
      SELECT count(*)::integer FROM gone
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.purge_old_audit_logs() RETURNS integer
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH gone AS (
        DELETE FROM public.audit_log a USING public.tenants t
        WHERE a.tenant_id = t.id
          AND a.created_at < now() - make_interval(years => greatest(t.audit_retention_years, 1))
        RETURNING 1)
      SELECT count(*)::integer FROM gone
    $$"""
    )
    for name in ("purge_audit_log()", "purge_old_audit_logs()"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{name} FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.purge_audit_log() TO janus_app")
    op.execute("GRANT EXECUTE ON FUNCTION public.purge_old_audit_logs() TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.purge_old_audit_logs()")
    op.execute("DROP FUNCTION IF EXISTS public.purge_audit_log()")
    op.drop_index("ix_audit_log_tenant_created", table_name="audit_log")
    op.drop_constraint("ck_tenants_audit_retention_years", "tenants", type_="check")
    op.drop_column("tenants", "audit_retention_years")
