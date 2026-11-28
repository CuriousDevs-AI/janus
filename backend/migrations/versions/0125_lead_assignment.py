"""How a workspace gives new leads an owner.

assignment_mode:
- "source_owner" (default, today's behaviour): a lead from a source goes to that source's owner.
- "round_robin": new leads from sources go to the next person in assignment_members, in turn.

assignment_cursor is the index of the last person given a lead; it is advanced under a row lock,
so two leads arriving together never go to the same person by accident.

Revision ID: 0125
Revises: 0124
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0125"
down_revision: str = "0124"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "crm_workspaces",
        sa.Column("assignment_mode", sa.String(20), nullable=False, server_default="source_owner"),
    )
    op.add_column(
        "crm_workspaces",
        sa.Column(
            "assignment_members",
            sa.ARRAY(sa.BigInteger()),
            nullable=False,
            server_default="{}",
        ),
    )
    op.add_column(
        "crm_workspaces",
        sa.Column("assignment_cursor", sa.Integer(), nullable=False, server_default="-1"),
    )
    op.create_check_constraint(
        "ck_crm_workspaces_assignment_mode",
        "crm_workspaces",
        "assignment_mode IN ('source_owner', 'round_robin')",
    )
    # Reading who owns which leads by owner and stage is the hot path for queues and counts.
    op.create_index(
        "ix_leads_tenant_owner_stage", "leads", ["tenant_id", "owner_id", "stage"]
    )


def downgrade() -> None:
    op.drop_index("ix_leads_tenant_owner_stage", table_name="leads")
    op.drop_constraint("ck_crm_workspaces_assignment_mode", "crm_workspaces", type_="check")
    op.drop_column("crm_workspaces", "assignment_cursor")
    op.drop_column("crm_workspaces", "assignment_members")
    op.drop_column("crm_workspaces", "assignment_mode")
