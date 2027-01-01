"""Debit notes against supplier bills are kept on the server

A debit note used to be a line in the saved workspace that changed no figure. One approved here
reduces what the company owes on its bill, the cost and the GST credit, in Finance and in the
Portfolio. Earlier notes stay in the workspace as the records they were.
"""

import sqlalchemy as sa
from alembic import op

revision = "0582"
down_revision = "0581"


def upgrade() -> None:
    op.create_table(
        "finance_debit_notes",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "bill_id",
            sa.BigInteger(),
            sa.ForeignKey("finance_bills.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("number", sa.String(20), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("noted_on", sa.Date(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_by_name", sa.String(160), nullable=False),
        sa.Column("decided_by_name", sa.String(160)),
        sa.Column("rejected_reason", sa.String(300)),
        sa.Column("idempotency_key", sa.String(80), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("amount_paise > 0", name="ck_finance_debit_notes_amount"),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')", name="ck_finance_debit_notes_status"
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_finance_debit_notes_number"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_finance_debit_notes_key"),
    )
    op.create_index("ix_finance_debit_notes_bill", "finance_debit_notes", ["tenant_id", "bill_id"])
    op.execute("ALTER TABLE finance_debit_notes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE finance_debit_notes FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_access ON finance_debit_notes "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON finance_debit_notes TO janus_app")
    # Company backups and the company's own export read it; a restore writes it.
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON finance_debit_notes TO janus_worker")


def downgrade() -> None:
    op.drop_table("finance_debit_notes")
