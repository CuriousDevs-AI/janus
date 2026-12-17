"""A task Janus withdrew is marked "withdrawn", an outcome nobody can set by hand

Withdrawn tasks were deleted + not done + outcome "cancelled", which a person can also set before
deleting a task, so that task came back under "Show withdrawn" and could be reopened. The tasks
an `activity.withdrawn` audit row names become "withdrawn"; the rest stay deleted.
"""

from alembic import op

revision = "0574"
down_revision = "0573"


def upgrade() -> None:
    op.execute(
        "UPDATE crm_activities a SET outcome = 'withdrawn'"
        " FROM (SELECT DISTINCT tenant_id, unnest(string_to_array(details->>'ids', ','))::bigint"
        " AS id FROM audit_log WHERE action = 'activity.withdrawn') w"
        " WHERE a.tenant_id = w.tenant_id AND a.id = w.id AND a.outcome = 'cancelled'"
        " AND a.deleted_at IS NOT NULL AND a.completed_at IS NULL"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE crm_activities SET outcome = 'cancelled'"
        " WHERE outcome = 'withdrawn' AND deleted_at IS NOT NULL AND completed_at IS NULL"
    )
