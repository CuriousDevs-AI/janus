"""Activities: reminders that are sent, automation tasks made once, notes logged as done.

- crm_activities.reminded_at: when the reminder went out (cleared when it moves, so it goes again).
- crm_activities.source_key: one key per automation run and step; unique per company, so a retried
  step cannot add the same task twice.
- claim_activity_reminder(): the worker takes one due reminder at a time (locked, skipped by other
  workers), across companies, without reading anything else.
- Existing data: open notes become logged (a note is a record, not a to-do), and open activities
  nobody was assigned go to the person who made them, so they show on someone's list.

Revision ID: 0130
Revises: 0129
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0130"
down_revision: str = "0129"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("crm_activities", sa.Column("reminded_at", sa.DateTime(timezone=True)))
    op.add_column("crm_activities", sa.Column("source_key", sa.String(120)))
    op.create_index(
        "uq_crm_activities_source_key",
        "crm_activities",
        ["tenant_id", "source_key"],
        unique=True,
        postgresql_where=sa.text("source_key IS NOT NULL"),
    )
    op.create_index(
        "ix_crm_activities_reminder_due",
        "crm_activities",
        ["remind_at"],
        postgresql_where=sa.text(
            "remind_at IS NOT NULL AND reminded_at IS NULL AND completed_at IS NULL"
            " AND deleted_at IS NULL"
        ),
    )
    op.execute(
        """CREATE FUNCTION public.claim_activity_reminder()
      RETURNS TABLE(id bigint, tenant_id bigint, assigned_to bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT a.id, a.tenant_id, a.assigned_to FROM public.crm_activities a
      WHERE a.remind_at <= now() AND a.reminded_at IS NULL AND a.completed_at IS NULL
        AND a.deleted_at IS NULL AND a.assigned_to IS NOT NULL
      ORDER BY a.remind_at LIMIT 1 FOR UPDATE OF a SKIP LOCKED
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_activity_reminder() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_activity_reminder() TO janus_worker")

    op.execute(
        "UPDATE crm_activities SET completed_at = created_at, completed_by = created_by"
        " WHERE kind = 'note' AND completed_at IS NULL AND deleted_at IS NULL"
    )
    op.execute(
        "UPDATE crm_activities SET assigned_to = COALESCE(owner_id, created_by)"
        " WHERE assigned_to IS NULL AND completed_at IS NULL AND deleted_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_activity_reminder()")
    op.drop_index("ix_crm_activities_reminder_due", table_name="crm_activities")
    op.drop_index("uq_crm_activities_source_key", table_name="crm_activities")
    op.drop_column("crm_activities", "source_key")
    op.drop_column("crm_activities", "reminded_at")
