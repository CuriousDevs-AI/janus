"""Automations: published versions, waits, failure notices, and the worker grants CRM steps need.

- `automation_workflow_versions`: what a workflow ran as when it was published. Runs bind to a
  version, so editing the draft never changes the live workflow or runs already started.
- `automation_workflows` gains the live version, who runs act as (the publisher), an owner who is
  told about failures, and a count of failed runs in a row (five in a row pauses it).
- `automation_executions` gains the version it runs, and `wake_at` for a run waiting on a Wait
  step; the worker claims a waiting run once it is due.
- `automation_notices`: in-app notices to a workflow's owner (a failed run, an automatic pause).
- Worker grants: create deals (create_deal), read quotes (quote triggers), pause a workflow and
  write notices. `users` stays limited to (id, name).

Workflows switched on before this migration get version 1 from what they hold now, acting as
the person who made them, so they keep running unchanged.

Revision ID: 0140
Revises: 0137
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0140"
down_revision: str = "0137"
branch_labels = None
depends_on = None

NEW_TABLES = ("automation_workflow_versions", "automation_notices")
WORKFLOW_COLUMNS = ("status", "failure_streak", "paused_reason", "last_alert_at")

CLAIM_OLD = """CREATE OR REPLACE FUNCTION public.claim_automation_execution()
  RETURNS TABLE(id bigint, tenant_id bigint)
  LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT e.id, e.tenant_id FROM public.automation_executions e
  WHERE e.status IN ('queued', 'approved')
  ORDER BY e.id LIMIT 1 FOR UPDATE SKIP LOCKED
$$"""
# A run due now: queued, approved, or waiting with its wake-up time passed.
CLAIM_NEW = """CREATE OR REPLACE FUNCTION public.claim_automation_execution()
  RETURNS TABLE(id bigint, tenant_id bigint)
  LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT e.id, e.tenant_id FROM public.automation_executions e
  WHERE e.status IN ('queued', 'approved')
     OR (e.status = 'waiting' AND e.wake_at <= now())
  ORDER BY e.id LIMIT 1 FOR UPDATE SKIP LOCKED
$$"""


def _tenant_table(name: str) -> None:
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_only ON {name} "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO janus_app")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {name}_id_seq TO janus_app")


def upgrade() -> None:
    op.create_table(
        "automation_workflow_versions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column(
            "workflow_id",
            sa.BigInteger(),
            sa.ForeignKey("automation_workflows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("trigger", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("actions", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("requires_approval", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("run_as_user_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("published_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column(
            "published_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("change_note", sa.String(500), nullable=False, server_default=""),
        sa.UniqueConstraint("workflow_id", "version", name="uq_automation_workflow_versions"),
    )
    op.create_index(
        "ix_automation_workflow_versions_tenant_id", "automation_workflow_versions", ["tenant_id"]
    )
    op.create_table(
        "automation_notices",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column(
            "workflow_id",
            sa.BigInteger(),
            sa.ForeignKey("automation_workflows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("execution_id", sa.BigInteger(), sa.ForeignKey("automation_executions.id")),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("message", sa.String(1000), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("read_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_automation_notices_user",
        "automation_notices",
        ["tenant_id", "user_id", "id"],
        postgresql_where=sa.text("read_at IS NULL"),
    )

    op.add_column("automation_workflows", sa.Column("live_version", sa.Integer()))
    op.add_column(
        "automation_workflows",
        sa.Column("run_as_user_id", sa.BigInteger(), sa.ForeignKey("users.id")),
    )
    op.add_column(
        "automation_workflows", sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("users.id"))
    )
    op.add_column(
        "automation_workflows",
        sa.Column("failure_streak", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("automation_workflows", sa.Column("paused_reason", sa.String(500)))
    op.add_column("automation_workflows", sa.Column("last_alert_at", sa.DateTime(timezone=True)))
    op.add_column("automation_executions", sa.Column("version", sa.Integer()))
    op.add_column("automation_executions", sa.Column("wake_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_automation_executions_waking",
        "automation_executions",
        ["wake_at"],
        postgresql_where=sa.text("status = 'waiting'"),
    )
    op.create_index(
        "ix_automation_executions_workflow",
        "automation_executions",
        ["tenant_id", "workflow_id", "id"],
    )

    # Every workflow has an owner; switched-on ones get version 1 from what they hold now.
    op.execute("UPDATE automation_workflows SET owner_id = created_by WHERE owner_id IS NULL")
    op.execute(
        "INSERT INTO automation_workflow_versions (tenant_id, workflow_id, version, trigger, "
        "actions, requires_approval, run_as_user_id, published_by, change_note) "
        "SELECT tenant_id, id, 1, trigger, actions, requires_approval, created_by, created_by, "
        "'Live before versions were kept' FROM automation_workflows "
        "WHERE status IN ('active', 'paused')"
    )
    op.execute(
        "UPDATE automation_workflows SET live_version = 1, run_as_user_id = created_by "
        "WHERE status IN ('active', 'paused')"
    )
    op.execute(
        "UPDATE automation_executions e SET version = 1 FROM automation_workflows w "
        "WHERE w.id = e.workflow_id AND w.live_version = 1 "
        "AND e.status IN ('queued', 'approved', 'pending_approval')"
    )

    for table in NEW_TABLES:
        _tenant_table(table)
    op.execute(CLAIM_NEW)

    op.execute("GRANT SELECT ON automation_workflow_versions TO janus_worker")
    op.execute("GRANT SELECT, INSERT ON automation_notices TO janus_worker")
    op.execute("GRANT USAGE ON SEQUENCE automation_notices_id_seq TO janus_worker")
    op.execute(
        f"GRANT UPDATE ({', '.join(WORKFLOW_COLUMNS)}) ON automation_workflows TO janus_worker"
    )
    op.execute("GRANT INSERT, UPDATE ON deals TO janus_worker")
    op.execute("GRANT USAGE ON SEQUENCE deals_id_seq TO janus_worker")
    op.execute("GRANT SELECT ON crm_quotes TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE SELECT ON crm_quotes FROM janus_worker")
    op.execute("REVOKE USAGE ON SEQUENCE deals_id_seq FROM janus_worker")
    op.execute("REVOKE INSERT, UPDATE ON deals FROM janus_worker")
    op.execute(
        f"REVOKE UPDATE ({', '.join(WORKFLOW_COLUMNS)}) ON automation_workflows FROM janus_worker"
    )
    op.execute(CLAIM_OLD)
    # Runs waiting on a Wait step cannot be carried on without it: they end as cancelled.
    op.execute(
        "UPDATE automation_executions SET status = 'cancelled', completed_at = now() "
        "WHERE status = 'waiting'"
    )
    op.drop_index("ix_automation_executions_workflow", "automation_executions")
    op.drop_index("ix_automation_executions_waking", "automation_executions")
    op.drop_column("automation_executions", "wake_at")
    op.drop_column("automation_executions", "version")
    for column in (
        "last_alert_at",
        "paused_reason",
        "failure_streak",
        "owner_id",
        "run_as_user_id",
        "live_version",
    ):
        op.drop_column("automation_workflows", column)
    op.drop_table("automation_notices")
    op.drop_table("automation_workflow_versions")
