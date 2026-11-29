"""Feedback on AI answers: was it helpful, yes or no, by feature.

The AI Dashboard scores every AI feature for the whole company from what people said about its
answers. Only the verdict is kept, never the question or the answer, so the company-wide score
reveals nothing anyone asked (their chats stay theirs alone, migration 0149).

Revision ID: 0151
Revises: 0150
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0151"
down_revision: str = "0150"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_feedback",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("feature", sa.String(80), nullable=False),
        sa.Column("helpful", sa.Boolean, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_ai_feedback_tenant_created", "ai_feedback", ["tenant_id", "created_at"])
    op.execute("ALTER TABLE ai_feedback ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE ai_feedback FORCE ROW LEVEL SECURITY")
    # Anyone in the company reads the verdicts (no text is kept); each person writes only their own.
    op.execute(
        "CREATE POLICY tenant_reads ON ai_feedback FOR SELECT USING (tenant_id = app_tenant())"
    )
    op.execute(
        "CREATE POLICY own_feedback ON ai_feedback FOR INSERT "
        "WITH CHECK (tenant_id = app_tenant() AND user_id = app_user())"
    )
    op.execute("GRANT SELECT, INSERT ON ai_feedback TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE ai_feedback_id_seq TO janus_app")


def downgrade() -> None:
    op.drop_table("ai_feedback")
