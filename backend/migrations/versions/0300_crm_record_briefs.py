"""AI on every record: the brief Janus Intelligence wrote for a lead, deal or customer, kept
until the record changes.

A brief costs one model call, so it is kept per record under a hash of everything the model was
given (the record's facts, the knowledge passages, the day and the model). The next person who
opens the record with exactly the same facts reads it for free; any change to the record (a call
logged, a stage moved, a note added) gives a new hash and a new brief. Only the newest brief per
record is kept. Rows hold no more than the record page already shows, and the hash means a row
is read only by someone who was given the same facts. The worker never touches it.

Revision ID: 0300
Revises: 0290
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0300"
down_revision: str = "0290"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT = "tenant_id = app_tenant()"


def upgrade() -> None:
    op.create_table(
        "crm_record_briefs",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("record_kind", sa.String(10), nullable=False),
        sa.Column("record_id", sa.BigInteger, nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("body", postgresql.JSONB, nullable=False),
        sa.Column("provider", sa.String(30), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "record_kind IN ('lead', 'deal', 'customer')", name="ck_crm_record_briefs_kind"
        ),
        sa.CheckConstraint("jsonb_typeof(body) = 'object'", name="ck_crm_record_briefs_body"),
        sa.UniqueConstraint(
            "tenant_id", "record_kind", "record_id", name="uq_crm_record_briefs_record"
        ),
    )
    op.execute("ALTER TABLE crm_record_briefs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_record_briefs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_briefs ON crm_record_briefs USING ({TENANT}) WITH CHECK ({TENANT})"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_record_briefs TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_record_briefs_id_seq TO janus_app")


def downgrade() -> None:
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE crm_record_briefs_id_seq FROM janus_app")
    op.execute("REVOKE SELECT, INSERT, UPDATE, DELETE ON crm_record_briefs FROM janus_app")
    op.drop_table("crm_record_briefs")
