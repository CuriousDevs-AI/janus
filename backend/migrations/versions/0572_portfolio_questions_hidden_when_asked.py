"""A Portfolio question keeps the CRM fields hidden from its asker when it was answered

A model's answer is free text: a figure in it can't be told apart field by field later. Each
question records, per company it drew on, the CRM fields the asker's role hid there at the time,
so a reader who has since lost a field is shown a notice instead of the answer. Questions kept
before this hold NULL, which reads as nothing hidden then.
"""

from alembic import op

revision = "0572"
down_revision = "0571"


def upgrade() -> None:
    op.execute("ALTER TABLE portfolio_questions ADD COLUMN hidden_when_asked jsonb")
    op.execute(
        "ALTER TABLE portfolio_questions ADD CONSTRAINT ck_portfolio_questions_hidden_when_asked"
        " CHECK (jsonb_typeof(hidden_when_asked) = 'object')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE portfolio_questions DROP COLUMN hidden_when_asked")
