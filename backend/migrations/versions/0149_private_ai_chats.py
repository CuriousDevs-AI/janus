"""Janus Intelligence chats are kept, and private to the person who asked.

ai_conversations and ai_messages hold each person's chat in each workspace, so it is still there
after a reload or on another device. Only that person can read it: not the owner, not an admin,
nobody else in the company. The database enforces it, so no screen or report can show it.

Revision ID: 0149
Revises: 0148
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0149"
down_revision: str = "0148"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_access ON ai_conversations")
    op.execute(
        "CREATE POLICY own_chats ON ai_conversations "
        "USING (tenant_id = app_tenant() AND user_id = app_user()) "
        "WITH CHECK (tenant_id = app_tenant() AND user_id = app_user())"
    )
    op.execute("DROP POLICY IF EXISTS tenant_access ON ai_messages")
    # A message is readable only through its conversation, which is its asker's alone.
    op.execute(
        "CREATE POLICY own_chat_messages ON ai_messages "
        "USING (tenant_id = app_tenant() AND conversation_id IN (SELECT id FROM ai_conversations)) "
        "WITH CHECK (tenant_id = app_tenant() "
        "AND conversation_id IN (SELECT id FROM ai_conversations))"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_conversations_person_workspace "
        "ON ai_conversations (tenant_id, user_id, workspace_id) WHERE status = 'active'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_ai_conversations_person_workspace")
    for table, policy in (("ai_messages", "own_chat_messages"), ("ai_conversations", "own_chats")):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
        op.execute(
            f"CREATE POLICY tenant_access ON {table} "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
