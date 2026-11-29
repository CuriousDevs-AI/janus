"""CRM background jobs: lead scores kept fresh and duplicate customers found by the worker.

- crm_jobs: one waiting job per company, kind and record ("rescore lead 42", "look for duplicate
  customers"). Asking again while one waits only moves it forward, so jobs never pile up; asking
  while it runs marks it to run once more afterwards (requested_at changes).
- crm_duplicate_scans: when each company was last checked for duplicates, and up to which customer.
- claim_crm_jobs(n): the worker takes up to n due jobs of one company and kind (locked, skipped by
  other workers). Each claim counts an attempt and pushes the job back, so a job that keeps failing
  is retried later, not in a tight loop.
- enqueue_crm_sweeps(): every few minutes the worker asks for open leads whose score is missing or
  a day old (the inactivity penalty grows each day without any event) and for a duplicate check in
  companies with new customers or none in a day.
- The worker may now read lead notes and write scores and duplicate groups.

Revision ID: 0181
Revises: 0180
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0181"
down_revision: str = "0180"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crm_jobs",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("ref_id", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column(
            "requested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "available_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("kind IN ('lead_score', 'duplicate_scan')", name="ck_crm_jobs_kind"),
        sa.UniqueConstraint("tenant_id", "kind", "ref_id", name="uq_crm_jobs_one_waiting"),
    )
    op.create_index("ix_crm_jobs_due", "crm_jobs", ["available_at", "id"])
    op.create_table(
        "crm_duplicate_scans",
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_contact_id", sa.BigInteger, nullable=False, server_default="0"),
    )
    for table in ("crm_jobs", "crm_duplicate_scans"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
    op.execute("GRANT SELECT, INSERT, UPDATE ON crm_jobs TO janus_app")
    op.execute("GRANT SELECT ON crm_duplicate_scans TO janus_app")
    op.execute("GRANT SELECT, UPDATE, DELETE ON crm_jobs TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE ON crm_duplicate_scans TO janus_worker")
    op.execute("GRANT SELECT ON lead_notes TO janus_worker")
    op.execute("GRANT INSERT, UPDATE ON crm_lead_scores TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_lead_scores_id_seq TO janus_worker")
    op.execute("GRANT SELECT, INSERT, DELETE ON crm_duplicate_groups TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_duplicate_groups_id_seq TO janus_worker")

    op.execute(
        """CREATE FUNCTION public.claim_crm_jobs(max_rows integer)
      RETURNS TABLE(id bigint, tenant_id bigint, kind varchar, ref_id bigint, attempts smallint,
                    requested_at timestamptz)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH first AS (
        SELECT j.tenant_id, j.kind FROM public.crm_jobs j
         WHERE j.available_at <= now()
         ORDER BY j.available_at, j.id LIMIT 1 FOR UPDATE SKIP LOCKED
      ), picked AS (
        SELECT j.id FROM public.crm_jobs j JOIN first f
          ON j.tenant_id = f.tenant_id AND j.kind = f.kind
         WHERE j.available_at <= now()
         ORDER BY j.available_at, j.id LIMIT max_rows FOR UPDATE OF j SKIP LOCKED
      )
      UPDATE public.crm_jobs c
         SET attempts = c.attempts + 1,
             available_at = now() + make_interval(mins => 2 * (c.attempts + 1))
        FROM picked p
       WHERE c.id = p.id
      RETURNING c.id, c.tenant_id, c.kind, c.ref_id, c.attempts, c.requested_at
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.enqueue_crm_sweeps()
      RETURNS integer
      LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      DECLARE scores integer; scans integer;
      BEGIN
        INSERT INTO public.crm_jobs (tenant_id, kind, ref_id)
        SELECT l.tenant_id, 'lead_score', l.id
          FROM public.leads l
          LEFT JOIN public.crm_lead_scores s ON s.tenant_id = l.tenant_id AND s.lead_id = l.id
         WHERE l.stage NOT IN ('converted', 'lost')
           AND (s.id IS NULL OR s.calculated_at < now() - interval '1 day')
         ORDER BY s.calculated_at NULLS FIRST, l.id
         LIMIT 2000
        ON CONFLICT (tenant_id, kind, ref_id) DO NOTHING;
        GET DIAGNOSTICS scores = ROW_COUNT;
        INSERT INTO public.crm_jobs (tenant_id, kind, ref_id)
        SELECT c.tenant_id, 'duplicate_scan', 0
          FROM (SELECT x.tenant_id, max(x.id) AS last_id FROM public.contacts x
                 WHERE x.archived_at IS NULL GROUP BY x.tenant_id HAVING count(*) > 1) c
          LEFT JOIN public.crm_duplicate_scans d ON d.tenant_id = c.tenant_id
         WHERE d.tenant_id IS NULL OR d.last_contact_id < c.last_id
            OR d.scanned_at < now() - interval '1 day'
        ON CONFLICT (tenant_id, kind, ref_id) DO NOTHING;
        GET DIAGNOSTICS scans = ROW_COUNT;
        RETURN scores + scans;
      END
    $$"""
    )
    for fn in ("claim_crm_jobs(integer)", "enqueue_crm_sweeps()"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{fn} TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.enqueue_crm_sweeps()")
    op.execute("DROP FUNCTION IF EXISTS public.claim_crm_jobs(integer)")
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE crm_duplicate_groups_id_seq FROM janus_worker")
    op.execute("REVOKE SELECT, INSERT, DELETE ON crm_duplicate_groups FROM janus_worker")
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE crm_lead_scores_id_seq FROM janus_worker")
    op.execute("REVOKE INSERT, UPDATE ON crm_lead_scores FROM janus_worker")
    op.execute("REVOKE SELECT ON lead_notes FROM janus_worker")
    op.drop_table("crm_duplicate_scans")
    op.drop_table("crm_jobs")
