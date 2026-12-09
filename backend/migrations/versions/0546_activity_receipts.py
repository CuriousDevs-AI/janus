"""An activity or note sent with an Idempotency-Key remembers the key's receipt

POST /v1/activities and POST /v1/leads/{id}/notes take an Idempotency-Key (the offline lists send
one with every change, and resend it after a lost answer). The key is kept as an ingest receipt
on the company's manual-entry connection, the way typed-in leads keep theirs (leads.receipt_id),
and the activity points at it, so a retry finds what the first request made. A receipt that is
removed only ends that: the activity keeps everything else.
"""

from alembic import op

revision = "0546"
down_revision = "0545"


def upgrade() -> None:
    op.execute("ALTER TABLE crm_activities ADD COLUMN receipt_id bigint")
    op.execute(
        "ALTER TABLE crm_activities ADD CONSTRAINT uq_crm_activities_receipt"
        " UNIQUE (tenant_id, receipt_id)"
    )
    op.execute(
        "ALTER TABLE crm_activities ADD CONSTRAINT fk_crm_activities_receipt"
        " FOREIGN KEY (tenant_id, receipt_id) REFERENCES ingest_receipts (tenant_id, id)"
        " ON DELETE SET NULL (receipt_id)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE crm_activities DROP COLUMN receipt_id")
