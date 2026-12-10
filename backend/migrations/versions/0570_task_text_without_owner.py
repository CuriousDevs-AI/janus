"""A task's text as it reads with Owner hidden

A sequence step's call or task is written with the owner's name, email and phone filled in
({{owner.*}}). Someone whose role hides Owner now reads the same text with those values hidden,
kept beside it when the task is made, instead of the names being searched for in the text.
"""

from alembic import op

revision = "0570"
down_revision = "0569"


def upgrade() -> None:
    op.execute("ALTER TABLE crm_activities ADD COLUMN owner_hidden_text jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE crm_activities DROP COLUMN owner_hidden_text")
