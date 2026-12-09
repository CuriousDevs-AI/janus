"""Tasks cut loose by a deleted lead keep no text

Deleting a lead withdrew the tasks filed on the lead alone and then cleared their lead, leaving
rows linked to no lead, customer or deal: shown nowhere, and out of reach of the customer's
erasure while their subject and notes could name the person. A lead deletion now keeps them on the
customer. The ones already cut loose cannot be traced back to a customer, so their text is
cleared the way erasure clears it. Withdrawn tasks their owner can still reopen are left alone.
"""

from alembic import op

revision = "0568"
down_revision = "0567"


def upgrade() -> None:
    op.execute("""UPDATE crm_activities
       SET subject = '[erased]', description = '', outcome_note = ''
     WHERE deleted_at IS NOT NULL
       AND lead_id IS NULL AND contact_id IS NULL AND deal_id IS NULL
       AND NOT (completed_at IS NULL AND outcome IS NOT DISTINCT FROM 'cancelled')""")


def downgrade() -> None:
    # The cleared text could name a person and is not brought back.
    pass
