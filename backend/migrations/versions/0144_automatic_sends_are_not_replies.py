"""Sequence messages and quote reminders are automatic: not a person's reply or first contact.

analytics_chat_reply() (0142) counts an outbound message with a sender as a person answering,
unless it came from a workflow (client_key "wf:..."). Sequences send as the lead's owner
("seq:...") and Quotes send reminders as the quote's owner ("quote:...:reminder:..."), both from
the worker; they now count as automatic messages, like a workflow's. A quote someone sends by
hand still counts as contact.

Revision ID: 0144
Revises: 0143
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0144"
down_revision: str = "0143"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "COALESCE(m.client_key, '') NOT LIKE 'wf:%'"
NEW = (
    "COALESCE(m.client_key, '') NOT LIKE 'wf:%' "
    "AND COALESCE(m.client_key, '') NOT LIKE 'seq:%' "
    "AND COALESCE(m.client_key, '') NOT LIKE 'quote:%:reminder:%'"
)


def _swap(before: str, after: str) -> None:
    # Rewrites only the condition, keeping the rest of the function as 0142 wrote it.
    op.execute(
        f"""DO $$
        DECLARE body text := pg_get_functiondef('public.analytics_chat_reply()'::regprocedure);
        BEGIN
          IF position($b${before}$b$ in body) = 0 THEN
            RAISE EXCEPTION 'analytics_chat_reply() is not as expected';
          END IF;
          EXECUTE replace(body, $b${before}$b$, $a${after}$a$);
        END $$"""
    )


def upgrade() -> None:
    _swap(OLD, NEW)


def downgrade() -> None:
    _swap(NEW, OLD)
