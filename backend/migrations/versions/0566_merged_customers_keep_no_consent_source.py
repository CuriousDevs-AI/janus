"""Customers merged away keep no consent source

A merge cleared the archived record's name, phone, email, company, GSTIN and place of supply but
not its consent source, free text such as "Email from <address>" that the API still served and the
kept customer's erasure never reached. Where the consent came from is in the consent log, which the
merge moved to the kept customer. Records a merge archived are the ones it renamed
"Merged into customer #<id>".
"""

from alembic import op

revision = "0566"
down_revision = "0565"


def upgrade() -> None:
    op.execute("""UPDATE contacts SET consent_source = NULL
     WHERE archived_at IS NOT NULL AND consent_source IS NOT NULL
       AND name LIKE 'Merged into customer #%'""")


def downgrade() -> None:
    # The cleared text is personal data and is not brought back.
    pass
