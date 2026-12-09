"""Open workflow runs are found by company without reading every run

Deleting a lead ends the company's runs that have not finished (business/engine.end_runs_about),
which read every run ever made. Open runs are few, so a partial index on them, company first,
keeps that bounded however many finished runs pile up.
"""

from alembic import op

revision = "0539"
down_revision = "0538"


def upgrade() -> None:
    op.execute(
        "CREATE INDEX ix_automation_executions_open ON automation_executions (tenant_id, id) "
        "WHERE status IN ('queued', 'approved', 'waiting', 'pending_approval')"
    )


def downgrade() -> None:
    op.execute("DROP INDEX ix_automation_executions_open")
