"""HR runs the month's payroll, and HR keeps files

Payslips also hold the unpaid days, the expense claims paid and loan instalments taken with the
salary, and the person's own UAN and bank (name and last four digits) as they were when the month
was locked. An Owner may open a locked month again, which removes its payslips, so the app may now
delete them. Months the Portfolio already ran get their run record, so HR sees them as locked.

hr_files holds receipts and documents people upload in HR: what each belongs to and whom it is
about here, the bytes in the file store.
"""

import sqlalchemy as sa
from alembic import op

revision = "0581"
down_revision = "0580"


def upgrade() -> None:
    op.add_column(
        "hr_payslips", sa.Column("unpaid_days", sa.Integer(), nullable=False, server_default="0")
    )
    for name in ("claims_paise", "loan_paise"):
        op.add_column(
            "hr_payslips", sa.Column(name, sa.BigInteger(), nullable=False, server_default="0")
        )
    op.add_column("hr_payslips", sa.Column("uan", sa.String(20)))
    op.add_column("hr_payslips", sa.Column("bank", sa.String(80)))
    op.create_check_constraint(
        "ck_hr_payslips_extras",
        "hr_payslips",
        "unpaid_days >= 0 AND claims_paise >= 0 AND loan_paise >= 0",
    )
    op.execute("GRANT DELETE ON hr_payslips TO janus_app")
    op.execute(
        """INSERT INTO hr_records
             (tenant_id, kind, key, subject, approvers, data, version, updated_by)
           SELECT p.tenant_id, 'payroll_run', 'pay-' || to_char(p.month, 'YYYY-MM'), 'company',
                  '{}',
                  jsonb_build_object(
                    'id', 'pay-' || to_char(p.month, 'YYYY-MM'),
                    'month', to_char(p.month, 'YYYY-MM'),
                    'status', 'locked',
                    'employeeCount', count(*),
                    'gross', sum(p.gross_paise) / 100,
                    'deductions', sum(p.gross_paise - p.net_paise) / 100,
                    'net', sum(p.net_paise) / 100,
                    'deltaPercent', 0,
                    'issueCount', 0,
                    'updatedAt', to_char(max(p.created_at), 'YYYY-MM-DD'),
                    'steps', '[]'::jsonb),
                  1, min(p.run_by)
             FROM hr_payslips p
            GROUP BY p.tenant_id, p.month
           ON CONFLICT (tenant_id, kind, key) DO NOTHING"""
    )
    op.create_table(
        "hr_files",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Random, and kept by a restored copy of the company, as HR's records name the file by it.
        sa.Column("file_key", sa.String(40), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("record_key", sa.String(80), nullable=False),
        sa.Column("subject", sa.String(80), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("mime", sa.String(120), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        # Where the bytes are in the file store: never shown to anyone.
        sa.Column("storage_key", sa.String(255), nullable=False),
        sa.Column("uploaded_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "kind IN ('expense', 'document', 'tax_declaration')", name="ck_hr_files_kind"
        ),
        sa.CheckConstraint("size_bytes > 0", name="ck_hr_files_size"),
        sa.UniqueConstraint("tenant_id", "file_key", name="uq_hr_files_key"),
    )
    op.create_index("ix_hr_files_record", "hr_files", ["tenant_id", "kind", "record_key"])
    op.execute("ALTER TABLE hr_files ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE hr_files FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_access ON hr_files "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON hr_files TO janus_app")
    # Company backups and the company's own export read it; a restore writes it.
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON hr_files TO janus_worker")


def downgrade() -> None:
    op.drop_table("hr_files")
    op.execute("REVOKE DELETE ON hr_payslips FROM janus_app")
    op.drop_constraint("ck_hr_payslips_extras", "hr_payslips")
    for name in ("bank", "uan", "loan_paise", "claims_paise", "unpaid_days"):
        op.drop_column("hr_payslips", name)
