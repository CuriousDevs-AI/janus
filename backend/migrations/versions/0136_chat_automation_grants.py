"""Customer chats, phase 6: what the worker needs to run chat workflow steps.

A workflow run (in the worker) may tag a chat, and may ask the company's AI for a summary note:
the worker reads the conversation tags and the company's AI key (as it already reads WhatsApp
tokens to send), and records the AI call's usage like any other AI call.

Revision ID: 0136
Revises: 0135
"""

from alembic import op

revision: str = "0136"
down_revision: str = "0135"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT SELECT, INSERT ON conversation_tags, conversation_tag_links TO janus_worker")
    op.execute("GRANT SELECT ON ai_credentials TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE ON ai_usage TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE SELECT, INSERT, UPDATE ON ai_usage FROM janus_worker")
    op.execute("REVOKE SELECT ON ai_credentials FROM janus_worker")
    op.execute(
        "REVOKE SELECT, INSERT ON conversation_tags, conversation_tag_links FROM janus_worker"
    )
