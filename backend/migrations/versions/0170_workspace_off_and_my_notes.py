"""A switched-off workspace runs no workflows, and each person's notes live on the server.

Deactivating a department workspace keeps every record; while it is off the API refuses its
routes (business/access.py) and, from here, the worker skips the runs of its workflows. They are
left as they were, so switching the workspace on again carries them on.

My notes (the sidebar's personal notes, tasks and reminders) were kept only in one browser. They
are one person's own: row-level security lets only that person read or change them, in any company.

business_workspace_members is no longer read or written: who opens a workspace comes from role
permissions plus extra access. The table is left in place (older migrations grant on it).

Revision ID: 0170
Revises: 0151
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0170"
down_revision: str = "0151"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CLAIM_OLD = """CREATE OR REPLACE FUNCTION public.claim_automation_execution()
  RETURNS TABLE(id bigint, tenant_id bigint)
  LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT e.id, e.tenant_id FROM public.automation_executions e
  WHERE e.status IN ('queued', 'approved')
     OR (e.status = 'waiting' AND e.wake_at <= now())
  ORDER BY e.id LIMIT 1 FOR UPDATE SKIP LOCKED
$$"""
# The same, without the runs of a workflow whose workspace the Owner has switched off.
CLAIM_NEW = """CREATE OR REPLACE FUNCTION public.claim_automation_execution()
  RETURNS TABLE(id bigint, tenant_id bigint)
  LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  SELECT e.id, e.tenant_id FROM public.automation_executions e
  WHERE (e.status IN ('queued', 'approved')
         OR (e.status = 'waiting' AND e.wake_at <= now()))
    AND NOT EXISTS (
      SELECT 1 FROM public.automation_workflows w
      JOIN public.business_workspaces b ON b.id = w.workspace_id
      WHERE w.id = e.workflow_id AND b.status <> 'active'
    )
  ORDER BY e.id LIMIT 1 FOR UPDATE OF e SKIP LOCKED
$$"""


def upgrade() -> None:
    op.execute(CLAIM_NEW)
    op.create_table(
        "personal_notes",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.String(10), nullable=False, server_default="note"),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("body", sa.String(5000), nullable=False, server_default=""),
        sa.Column("due_date", sa.Date),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("pinned", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("color", sa.String(10), nullable=False, server_default="default"),
        sa.Column("tags", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("kind IN ('note', 'task', 'reminder')", name="ck_personal_notes_kind"),
    )
    op.create_index("ix_personal_notes_user", "personal_notes", ["user_id", "id"])
    op.execute("ALTER TABLE personal_notes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE personal_notes FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_notes ON personal_notes "
        "USING (user_id = app_user()) WITH CHECK (user_id = app_user())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON personal_notes TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE personal_notes_id_seq TO janus_app")


def downgrade() -> None:
    op.drop_table("personal_notes")
    op.execute(CLAIM_OLD)
