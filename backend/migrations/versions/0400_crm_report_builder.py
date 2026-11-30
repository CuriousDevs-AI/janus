"""The report builder (CRM & Sales → Reports): saved reports, pins to the CRM Overview, and
scheduled email delivery by the worker.

- crm_reports: a report's definition (never its figures), its folder, who it is shared with
  (private, team or company) and its email schedule. Tenant-only RLS.
- crm_report_pins: who pinned which report to their CRM Overview. Tenant-only RLS.
- claim_crm_report_schedule(): the worker's next due schedule with its recipients who are still
  active members (SECURITY DEFINER, like claim_report_schedule), locked until rescheduled.
- The worker reads and reschedules crm_reports; it already reads the CRM records it reports on.

Revision ID: 0400
Revises: 0340
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0400"
down_revision: str = "0340"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TABLES = ("crm_reports", "crm_report_pins")


def upgrade() -> None:
    op.create_table(
        "crm_reports",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.String(500), nullable=False, server_default=""),
        sa.Column("folder", sa.String(60), nullable=False, server_default=""),
        sa.Column("visibility", sa.String(10), nullable=False, server_default="private"),
        sa.Column("spec", JSONB, nullable=False),
        sa.Column("schedule_frequency", sa.String(10), nullable=True),
        sa.Column(
            "schedule_recipients", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_problem", sa.String(500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "visibility IN ('private', 'team', 'company')", name="ck_crm_reports_visibility"
        ),
        sa.CheckConstraint(
            "schedule_frequency IS NULL OR schedule_frequency IN ('daily', 'weekly', 'monthly')",
            name="ck_crm_reports_frequency",
        ),
        sa.CheckConstraint(
            "(schedule_frequency IS NULL) = (next_due_at IS NULL)", name="ck_crm_reports_due"
        ),
    )
    op.create_index("ix_crm_reports_tenant", "crm_reports", ["tenant_id", "owner_id"])
    op.create_index(
        "ix_crm_reports_due",
        "crm_reports",
        ["next_due_at"],
        postgresql_where=sa.text("next_due_at IS NOT NULL"),
    )
    op.create_table(
        "crm_report_pins",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column(
            "report_id", sa.BigInteger, sa.ForeignKey("crm_reports.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("user_id", "report_id", name="uq_crm_report_pins"),
    )
    op.create_index("ix_crm_report_pins_tenant_user", "crm_report_pins", ["tenant_id", "user_id"])
    for table in NEW_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_reports, crm_report_pins TO janus_app")
    op.execute("GRANT SELECT, UPDATE ON crm_reports TO janus_worker")
    op.execute(
        """CREATE FUNCTION public.claim_crm_report_schedule()
      RETURNS TABLE(id bigint, tenant_id bigint, recipients jsonb)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT r.id, r.tenant_id, COALESCE((
        SELECT jsonb_agg(jsonb_build_object('id', u.id, 'email', u.email, 'name', u.name)
                         ORDER BY u.id)
        FROM public.memberships m JOIN public.users u ON u.id = m.user_id
        WHERE m.tenant_id = r.tenant_id AND m.status = 'active' AND u.deleted_at IS NULL
          AND r.schedule_recipients @> to_jsonb(u.id)
      ), '[]'::jsonb)
      FROM public.crm_reports r
      WHERE r.next_due_at IS NOT NULL AND r.next_due_at <= now()
      ORDER BY r.next_due_at LIMIT 1 FOR UPDATE OF r SKIP LOCKED
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_crm_report_schedule() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_crm_report_schedule() TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_crm_report_schedule()")
    op.execute("REVOKE SELECT, UPDATE ON crm_reports FROM janus_worker")
    op.execute(
        "REVOKE SELECT, INSERT, UPDATE, DELETE ON crm_reports, crm_report_pins FROM janus_app"
    )
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
