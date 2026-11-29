"""One place for notes: crm_activities rows of kind 'note'.

Notes were kept three ways: follow-up notes on a lead (lead_notes), notes on a deal (already
crm_activities, kind 'note') and notes on a customer (customer_notes). Each showed only on its own
record. From here every note is a crm_activities row of kind 'note' carrying the lead, deal and
customer it concerns, so a note shows on the lead, its deal and its customer alike; the lead's
"next follow-up" written with a note is kept in the new column follow_up_on.

Every lead note and customer note is copied with its author, its text, its follow-up date and the
time it was written. Each copy carries source_key 'lead_note:<id>' or 'customer_note:<id>' (unique
per company), so running this twice copies nothing twice. Deal notes get their lead filled in, and
their follow-up date (the day they were due, in India) copied to follow_up_on.

lead_notes and customer_notes are left in place, unread and no longer written; a later migration
can drop them once this has run everywhere. The first note on a lead still counts as its first
touch (migration 0148's rule), now from crm_activities.

Revision ID: 0183
Revises: 0151
"""

from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0183"
down_revision: str = "0151"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("crm_activities", sa.Column("follow_up_on", sa.Date))
    op.create_index(
        "ix_crm_activities_tenant_notes",
        "crm_activities",
        ["tenant_id", "kind", "created_at"],
        postgresql_where=sa.text("kind = 'note' AND deleted_at IS NULL"),
    )
    # A written follow-up counts as contact (migration 0148 did this for lead_notes): the first
    # note a person writes on a lead is its first touch.
    op.execute(
        """CREATE FUNCTION public.analytics_note_activity_touch() RETURNS trigger
      LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
      BEGIN
        IF NEW.kind = 'note' AND NEW.lead_id IS NOT NULL AND NEW.source = 'manual'
           AND NEW.deleted_at IS NULL THEN
          UPDATE public.leads
          SET first_touched_at = NEW.created_at, first_touch_kind = 'follow_up',
              first_touched_by = NEW.created_by
          WHERE tenant_id = NEW.tenant_id AND id = NEW.lead_id AND created_at <= NEW.created_at
            AND (first_touched_at IS NULL OR first_touched_at > NEW.created_at);
        END IF;
        RETURN NULL;
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER analytics_note_activity_touch AFTER INSERT ON crm_activities "
        "FOR EACH ROW EXECUTE FUNCTION public.analytics_note_activity_touch()"
    )
    copy_notes(op.execute)


def copy_notes(execute: Callable[[str], object]) -> None:
    """Fills the one store from the old tables; safe to run again (tests call it directly)."""
    # Deal notes: the lead they belong to, and the follow-up day they were saved with.
    execute(
        """
        UPDATE crm_activities a SET lead_id = d.lead_id
        FROM deals d
        WHERE a.kind = 'note' AND a.lead_id IS NULL AND a.deal_id IS NOT NULL
          AND d.tenant_id = a.tenant_id AND d.id = a.deal_id
        """
    )
    execute(
        """
        UPDATE crm_activities SET follow_up_on = (due_at AT TIME ZONE 'Asia/Kolkata')::date
        WHERE kind = 'note' AND follow_up_on IS NULL AND due_at IS NOT NULL
          AND outcome = 'follow_up'
        """
    )
    # Lead notes: on the lead, its customer and (when there is one) its deal.
    execute(
        """
        INSERT INTO crm_activities (tenant_id, kind, subject, description, lead_id, deal_id,
            contact_id, owner_id, assigned_to, created_by, completed_by, completed_at,
            follow_up_on, outcome, source, source_key, crm_id, created_at)
        SELECT n.tenant_id, 'note', 'Follow-up note', n.body, n.lead_id, d.id, l.contact_id,
            n.author_id, n.author_id, n.author_id, n.author_id, n.created_at,
            n.next_follow_up_on, CASE WHEN n.next_follow_up_on IS NOT NULL THEN 'follow_up' END,
            'manual', 'lead_note:' || n.id, l.crm_id, n.created_at
        FROM lead_notes n
        JOIN leads l ON l.tenant_id = n.tenant_id AND l.id = n.lead_id
        LEFT JOIN deals d ON d.tenant_id = n.tenant_id AND d.lead_id = n.lead_id
        ON CONFLICT (tenant_id, source_key) WHERE source_key IS NOT NULL DO NOTHING
        """
    )
    # Customer notes: on the customer only.
    execute(
        """
        INSERT INTO crm_activities (tenant_id, kind, subject, description, contact_id, owner_id,
            assigned_to, created_by, completed_by, completed_at, source, source_key, created_at)
        SELECT n.tenant_id, 'note', 'Note', n.body, n.contact_id, n.author_id, n.author_id,
            n.author_id, n.author_id, n.created_at, 'manual', 'customer_note:' || n.id,
            n.created_at
        FROM customer_notes n
        ON CONFLICT (tenant_id, source_key) WHERE source_key IS NOT NULL DO NOTHING
        """
    )


def downgrade() -> None:
    # The old tables were never emptied, so only the copies go.
    op.execute(
        "DELETE FROM crm_activities WHERE source_key LIKE 'lead_note:%' "
        "OR source_key LIKE 'customer_note:%'"
    )
    op.execute("DROP TRIGGER IF EXISTS analytics_note_activity_touch ON crm_activities")
    op.execute("DROP FUNCTION IF EXISTS public.analytics_note_activity_touch()")
    op.drop_index("ix_crm_activities_tenant_notes", table_name="crm_activities")
    op.drop_column("crm_activities", "follow_up_on")
