"""A written follow-up counts as contact.

A rep who writes a follow-up on a lead ("Spoke to him, call back Monday") has reached the lead:
the lead moves from New to Contacted. Speed to lead did not see it, as it counted only chats,
emails and calls or meetings logged as done, so a lead could read "Contacted" in the funnel and
"not contacted" on the Overview. The first follow-up note now counts as the first touch.

Revision ID: 0148
Revises: 0147
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0148"
down_revision: str = "0147"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = "('chat', 'email', 'call', 'meeting')"
NEW_KINDS = "('chat', 'email', 'call', 'meeting', 'follow_up')"


def upgrade() -> None:
    op.drop_constraint("ck_leads_first_touch_kind", "leads", type_="check")
    op.create_check_constraint(
        "ck_leads_first_touch_kind",
        "leads",
        f"first_touch_kind IS NULL OR first_touch_kind IN {NEW_KINDS}",
    )
    op.execute(
        """CREATE FUNCTION public.analytics_note_touch() RETURNS trigger
      LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
      BEGIN
        UPDATE public.leads
        SET first_touched_at = NEW.created_at, first_touch_kind = 'follow_up',
            first_touched_by = NEW.author_id
        WHERE tenant_id = NEW.tenant_id AND id = NEW.lead_id AND created_at <= NEW.created_at
          AND (first_touched_at IS NULL OR first_touched_at > NEW.created_at);
        RETURN NULL;
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER analytics_note_touch AFTER INSERT ON lead_notes "
        "FOR EACH ROW EXECUTE FUNCTION public.analytics_note_touch()"
    )
    # Follow-ups already written.
    op.execute(
        """WITH firsts AS (
          SELECT DISTINCT ON (n.lead_id) n.tenant_id, n.lead_id, n.created_at, n.author_id
          FROM lead_notes n JOIN leads l ON l.id = n.lead_id AND l.tenant_id = n.tenant_id
          WHERE n.created_at >= l.created_at
          ORDER BY n.lead_id, n.created_at
        )
        UPDATE leads l SET first_touched_at = f.created_at, first_touch_kind = 'follow_up',
                           first_touched_by = f.author_id
        FROM firsts f
        WHERE l.id = f.lead_id AND l.tenant_id = f.tenant_id
          AND (l.first_touched_at IS NULL OR l.first_touched_at > f.created_at)"""
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS analytics_note_touch ON lead_notes")
    op.execute("DROP FUNCTION IF EXISTS public.analytics_note_touch()")
    op.execute(
        "UPDATE leads SET first_touched_at = NULL, first_touch_kind = NULL, "
        "first_touched_by = NULL WHERE first_touch_kind = 'follow_up'"
    )
    op.drop_constraint("ck_leads_first_touch_kind", "leads", type_="check")
    op.create_check_constraint(
        "ck_leads_first_touch_kind",
        "leads",
        f"first_touch_kind IS NULL OR first_touch_kind IN {OLD_KINDS}",
    )
