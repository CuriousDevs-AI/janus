"""Tasks Janus withdrew before withdrawals were audited are marked "withdrawn" too

0574 marks the tasks an `activity.withdrawn` audit row names, but Janus withdrew tasks from 29
November and wrote that row only from 9 December, so the older ones left "Show withdrawn" and
could not be reopened. They are known by what the withdrawal itself left: a follow-up, sequence,
automation or AI task with one of its fixed reasons or, for an automation's or the AI's call or
email, the words of the note written on its lead at that moment (the reason notes gave then).

A task a person deleted always has its own delete row in the audit log, or went with a lead
deleted at that moment. Those are left as they are, whatever their outcome and note say.
"""

import sqlalchemy as sa
from alembic import op

revision = "0575"
down_revision = "0574"

# An audit row written in the same request as the task's deletion.
_THEN = (
    "l.tenant_id = a.tenant_id AND l.created_at"
    " BETWEEN a.deleted_at - interval '1 minute' AND a.deleted_at + interval '1 minute'"
)

MARK = f"""
    WITH by_hand AS (
      SELECT tenant_id, (details->>'activity_id')::bigint AS id FROM audit_log
       WHERE action = 'activity.deleted'
      UNION
      SELECT tenant_id, jsonb_array_elements_text(details->'ids')::bigint FROM audit_log
       WHERE action = 'activity.bulk_delete'
    )
    UPDATE crm_activities a SET outcome = 'withdrawn'
     WHERE a.outcome = 'cancelled' AND a.deleted_at IS NOT NULL AND a.completed_at IS NULL
       AND a.source IN ('follow_up', 'sequence', 'automation', 'ai')
       AND (a.outcome_note IN
              ('Deal won.', 'Deal lost.', 'Lead lost.', 'Lead converted to a deal.')
            OR (a.source IN ('automation', 'ai') AND a.kind IN ('call', 'email')
                AND a.outcome_note <> ''
                AND EXISTS (SELECT 1 FROM audit_log l WHERE {_THEN}
                             AND l.action = 'lead.followed_up'
                             AND l.details->>'lead_id' = a.lead_id::text)))
       AND NOT EXISTS (SELECT 1 FROM by_hand h WHERE h.tenant_id = a.tenant_id AND h.id = a.id)
       AND NOT (a.lead_id IS NULL
                AND EXISTS (SELECT 1 FROM audit_log l WHERE {_THEN}
                             AND l.action IN ('lead.deleted', 'lead.bulk_deleted')))
"""

# Back to what 0574 left: only the tasks an audit row names stay "withdrawn".
UNMARK = """
    WITH named AS (
      SELECT tenant_id, unnest(string_to_array(details->>'ids', ','))::bigint AS id
        FROM audit_log WHERE action = 'activity.withdrawn'
    )
    UPDATE crm_activities a SET outcome = 'cancelled'
     WHERE a.outcome = 'withdrawn' AND a.deleted_at IS NOT NULL AND a.completed_at IS NULL
       AND NOT EXISTS (SELECT 1 FROM named n WHERE n.tenant_id = a.tenant_id AND n.id = a.id)
"""


def upgrade() -> None:
    op.execute(sa.text(MARK))


def downgrade() -> None:
    op.execute(sa.text(UNMARK))
