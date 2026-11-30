"""Janus Intelligence proposes CRM changes; nothing changes until the person approves.

ai_actions keeps each proposal (a task, a logged call, a new lead, a stage move, a hand-over or a
lead's details) with what it will do, in plain words, and what happened when it was approved,
rejected or let lapse after a day. Like the chats it comes from (migration 0149), a proposal is
private to the person who asked: nobody else in the company reads, approves or rejects it, and the
database refuses them. The worker never touches it.

Revision ID: 0280
Revises: 0270
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0280"
down_revision: str = "0270"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OWN = "tenant_id = app_tenant() AND user_id = app_user()"


def upgrade() -> None:
    op.create_table(
        "ai_actions",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("workspace", sa.String(40), nullable=False, server_default="crm-sales"),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("payload", postgresql.JSONB, nullable=False),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column(
            "fields", postgresql.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("status", sa.String(20), nullable=False, server_default="proposed"),
        sa.Column("result", postgresql.JSONB),
        sa.Column("error", sa.Text),
        sa.Column("source", sa.String(10), nullable=False, server_default="rules"),
        sa.Column(
            "conversation_id",
            sa.BigInteger,
            sa.ForeignKey("ai_conversations.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now() + interval '24 hours'"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('proposed', 'approved', 'rejected', 'done', 'failed', 'expired')",
            name="ck_ai_actions_status",
        ),
        sa.CheckConstraint("source IN ('rules', 'ai')", name="ck_ai_actions_source"),
        sa.CheckConstraint(
            "kind IN ('create_task', 'log_activity', 'create_lead', 'move_deal_stage',"
            " 'move_lead_stage', 'assign_lead', 'update_lead')",
            name="ck_ai_actions_kind",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object' AND jsonb_typeof(fields) = 'array'",
            name="ck_ai_actions_json",
        ),
    )
    op.create_index(
        "ix_ai_actions_person", "ai_actions", ["tenant_id", "user_id", "status", "id"]
    )
    op.execute("ALTER TABLE ai_actions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ai_actions FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY own_actions ON ai_actions USING ({OWN}) WITH CHECK ({OWN})")
    op.execute("GRANT SELECT, INSERT, UPDATE ON ai_actions TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE ai_actions_id_seq TO janus_app")


def downgrade() -> None:
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE ai_actions_id_seq FROM janus_app")
    op.execute("REVOKE SELECT, INSERT, UPDATE ON ai_actions FROM janus_app")
    op.drop_table("ai_actions")
