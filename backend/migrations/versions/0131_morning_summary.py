"""The 9:30 morning summary of each person's activities.

crm_activity_digests: per person and company, whether they want it (on unless they turn it off) and
the India day it last went out, so it goes once a day. claim_morning_summary(): the worker takes
one person who is due (after 9:30 India time, not sent today, with something due today or overdue),
locked against other workers.

Revision ID: 0131
Revises: 0130
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0131"
down_revision: str = "0130"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "crm_activity_digests",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("last_sent_on", sa.Date),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", "user_id", name="uq_crm_activity_digests_person"),
    )
    op.execute("ALTER TABLE crm_activity_digests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_activity_digests FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON crm_activity_digests "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON crm_activity_digests TO janus_app, janus_worker")
    op.execute(
        """CREATE FUNCTION public.claim_morning_summary()
      RETURNS TABLE(tenant_id bigint, user_id bigint, email text, name text)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT m.tenant_id, m.user_id, u.email::text, u.name::text
      FROM public.memberships m
      JOIN public.users u ON u.id = m.user_id AND u.deleted_at IS NULL
      LEFT JOIN public.crm_activity_digests d
        ON d.tenant_id = m.tenant_id AND d.user_id = m.user_id
      WHERE m.status = 'active'
        AND (now() AT TIME ZONE 'Asia/Kolkata')::time >= time '09:30'
        AND COALESCE(d.enabled, true)
        AND (d.last_sent_on IS NULL OR d.last_sent_on < (now() AT TIME ZONE 'Asia/Kolkata')::date)
        AND EXISTS (
          SELECT 1 FROM public.crm_activities a
          WHERE a.tenant_id = m.tenant_id AND a.assigned_to = m.user_id
            AND a.completed_at IS NULL AND a.deleted_at IS NULL
            AND a.due_at < ((now() AT TIME ZONE 'Asia/Kolkata')::date + 1)::timestamp
                           AT TIME ZONE 'Asia/Kolkata'
        )
      ORDER BY m.tenant_id, m.user_id
      LIMIT 1 FOR UPDATE OF m SKIP LOCKED
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_morning_summary() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_morning_summary() TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_morning_summary()")
    op.drop_table("crm_activity_digests")
