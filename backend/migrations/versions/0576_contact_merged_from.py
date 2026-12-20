"""A customer keeps the names, emails and phones of the records merged into them

A merge blanks the other record, so its name, email and phone were known nowhere afterwards, and
erasing the kept customer left them in text written before the merge (a support ticket's subject).
They now stay on the kept customer, where the access export shows them and the erasure clears
them. Nothing is filled in for earlier merges: what the other record held is already gone.
"""

from alembic import op

revision = "0576"
down_revision = "0575"


def upgrade() -> None:
    op.execute("ALTER TABLE contacts ADD COLUMN merged_from jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE contacts DROP COLUMN merged_from")
