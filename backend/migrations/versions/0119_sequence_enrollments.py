"""Sequence enrollment and step execution tables.

Revision ID: 0119
Revises: 0118
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0119"
down_revision: str = "0118"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crm_sequence_enrollments",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False, index=True),
        sa.Column(
            "sequence_id",
            sa.BigInteger,
            sa.ForeignKey("crm_email_sequences.id"),
            nullable=False,
        ),
        sa.Column(
            "lead_id",
            sa.BigInteger,
            sa.ForeignKey("crm_leads.id"),
            nullable=False,
        ),
        sa.Column("contact_id", sa.BigInteger, nullable=True),
        sa.Column("current_step", sa.Integer, nullable=False, server_default="0"),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="active",
        ),
        sa.Column("enrolled_by", sa.BigInteger, nullable=False),
        sa.Column(
            "enrolled_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("next_step_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "sequence_id", "lead_id", name="uq_enrollment_tenant_seq_lead"),
    )
    op.create_index(
        "ix_enrollment_worker",
        "crm_sequence_enrollments",
        ["tenant_id", "status", "next_step_at"],
    )

    op.create_table(
        "crm_sequence_step_executions",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False, index=True),
        sa.Column(
            "enrollment_id",
            sa.BigInteger,
            sa.ForeignKey("crm_sequence_enrollments.id"),
            nullable=False,
        ),
        sa.Column("step_index", sa.Integer, nullable=False),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", JSONB, nullable=True),
        sa.UniqueConstraint("enrollment_id", "step_index", name="uq_step_exec_enrollment_step"),
    )


def downgrade() -> None:
    op.drop_table("crm_sequence_step_executions")
    op.drop_index("ix_enrollment_worker", table_name="crm_sequence_enrollments")
    op.drop_table("crm_sequence_enrollments")
