"""A notice when something you asked for is decided

A purchase requisition approved or rejected now tells whoever raised it (operations/router), as a
new notification kind added to whichever kinds exist now.
"""

from alembic import op

revision = "0580"
down_revision = "0579"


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
    op.execute(_kinds("", ", ''request_decided''"))


def downgrade() -> None:
    op.execute("DELETE FROM notification_events WHERE kind = 'request_decided'")
    op.execute(_kinds("AND m[1] <> 'request_decided'", ""))
