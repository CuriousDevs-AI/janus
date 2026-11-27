"""Create message_templates and template_versions tables.

Revision ID: 0117
Revises: 0116
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision: str = "0117"
down_revision: str | None = "0116"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "message_templates",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False, index=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("category", sa.String(50), nullable=True),
        sa.Column("language", sa.String(20), nullable=False, server_default="en"),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("subject", sa.String(500), nullable=False, server_default=""),
        sa.Column("preheader", sa.String(250), nullable=False, server_default=""),
        sa.Column("sender_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("sender_email", sa.String(200), nullable=False, server_default=""),
        sa.Column("reply_to", sa.String(200), nullable=False, server_default=""),
        sa.Column("body_html", sa.Text, nullable=False, server_default=""),
        sa.Column("body_text", sa.Text, nullable=False, server_default=""),
        sa.Column("components", JSONB, nullable=True),
        sa.Column("variables", JSONB, nullable=False, server_default="[]"),
        sa.Column("tags", JSONB, nullable=False, server_default="[]"),
        sa.Column("folder", sa.String(100), nullable=True),
        sa.Column("provider_template_id", sa.String(200), nullable=True),
        sa.Column("provider_status", sa.String(50), nullable=True),
        sa.Column("rejection_reason", sa.Text, nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("quality_rating", sa.String(20), nullable=True),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("usage_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("created_by", sa.BigInteger, nullable=False),
        sa.Column("updated_by", sa.BigInteger, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("channel IN ('email', 'whatsapp', 'instagram')", name="ck_message_templates_channel"),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'ready', 'submitted', 'pending_review', "
            "'approved', 'rejected', 'paused', 'disabled', 'archived')",
            name="ck_message_templates_status",
        ),
    )
    op.create_index("ix_message_templates_tenant_channel", "message_templates", ["tenant_id", "channel"])
    op.create_index("ix_message_templates_tenant_status", "message_templates", ["tenant_id", "status"])

    op.create_table(
        "template_versions",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("template_id", sa.BigInteger, sa.ForeignKey("message_templates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("changed_by", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_template_versions_template", "template_versions", ["template_id"])


def downgrade() -> None:
    op.drop_table("template_versions")
    op.drop_table("message_templates")
