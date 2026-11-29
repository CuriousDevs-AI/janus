"""Drop the legacy CRM email templates table.

crm_email_templates was the first home of email templates. Its rows were copied into
message_templates (0124) and the sequences use those (0138); nothing has read or written it since,
and its /email-templates API is removed. (The old crm_email_sequences table already became
crm_sequences in 0138, so there is nothing more to drop for it.)

Downgrade recreates the empty table with its tenant policy; the rows are not restored.

Revision ID: 0186
Revises: 0185
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0186"
down_revision: str = "0185"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("crm_email_templates")


def downgrade() -> None:
    op.create_table(
        "crm_email_templates",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False, index=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("subject", sa.String(500), nullable=False, server_default=""),
        sa.Column("body_html", sa.Text, nullable=False, server_default=""),
        sa.Column("variables", sa.JSON, nullable=False, server_default="[]"),
        sa.Column("category", sa.String(50), nullable=True),
        sa.Column("active", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("created_by", sa.BigInteger, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.execute("ALTER TABLE crm_email_templates ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_email_templates FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_access ON crm_email_templates USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_email_templates TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_email_templates_id_seq TO janus_app")
