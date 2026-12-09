"""A notice when someone gives you a task

A task planned for someone else, or handed over to them, now tells that person
(crm/activities._tell_given), as a new notification kind added to whichever kinds exist now.
"""

from alembic import op

revision = "0541"
down_revision = "0540"


def _kinds(keep: str, extra: str) -> str:
    """Rebuilds the kinds check from the kinds it holds now (`keep` filters them), plus `extra`."""
    return f"""DO $$
      DECLARE kinds text;
      BEGIN
        SELECT string_agg(DISTINCT quote_literal(m[1]), ', ') INTO kinds
          FROM pg_constraint c,
               regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_]+)''', 'g') AS m
         WHERE c.conname = 'ck_notification_events_kind' {keep};
        EXECUTE 'ALTER TABLE notification_events DROP CONSTRAINT ck_notification_events_kind';
        EXECUTE 'ALTER TABLE notification_events ADD CONSTRAINT ck_notification_events_kind '
             || 'CHECK (kind IN (' || kinds || '{extra}))';
      END $$"""


def upgrade() -> None:
    op.execute(_kinds("", ", ''task_assigned''"))


def downgrade() -> None:
    op.execute("DELETE FROM notification_events WHERE kind = 'task_assigned'")
    op.execute(_kinds("AND m[1] <> 'task_assigned'", ""))
