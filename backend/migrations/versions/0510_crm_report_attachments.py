"""Scheduled builder reports can carry the report as a file.

crm_reports.schedule_attach   none, csv, pdf or both: what each recipient's email carries, built
                              for that recipient's own role. Existing schedules stay "none".

No new table and no new grants: janus_app and janus_worker already read and update crm_reports.

Revision ID: 0510
Revises: 0500
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0510"
down_revision: str = "0500"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "crm_reports",
        sa.Column("schedule_attach", sa.String(4), nullable=False, server_default="none"),
    )
    op.create_check_constraint(
        "ck_crm_reports_attach",
        "crm_reports",
        "schedule_attach IN ('none', 'csv', 'pdf', 'both')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_crm_reports_attach", "crm_reports", type_="check")
    op.drop_column("crm_reports", "schedule_attach")
