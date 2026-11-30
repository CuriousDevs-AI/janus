"""Notification preferences: what each person wants to hear about, and where.

One row per person per company (user_notification_prefs, unique on tenant and user): for each
kind of notification (a lead given to you, your quote opened, accepted or declined, a customer
waiting for your reply), whether it shows in the bell, as a browser notification, or by email.
No row means the defaults, kept in the code (crm/notification_prefs.py), so changing a default
needs no migration. Each row is the person's alone: not the owner, not an admin. The worker reads
it, under that person's context, before it sends a browser notification or an email.

Revision ID: 0250
Revises: 0187
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0250"
down_revision: str = "0187"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OWN = "tenant_id = app_tenant() AND user_id = app_user()"


def upgrade() -> None:
    op.create_table(
        "user_notification_prefs",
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
        sa.Column(
            "prefs",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("jsonb_typeof(prefs) = 'object'", name="ck_user_notification_prefs"),
        sa.UniqueConstraint("tenant_id", "user_id", name="uq_user_notification_prefs_person"),
    )
    op.execute("ALTER TABLE user_notification_prefs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_notification_prefs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY own_prefs ON user_notification_prefs USING ({OWN}) WITH CHECK ({OWN})"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON user_notification_prefs TO janus_app")
    # The worker only reads them, with the recipient's context set, before pushing or emailing.
    op.execute("GRANT SELECT ON user_notification_prefs TO janus_worker")
    # The worker emails only a verified sign-in address.
    op.execute("GRANT SELECT (email_verified_at) ON users TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE user_notification_prefs_id_seq TO janus_app")


def downgrade() -> None:
    op.execute("REVOKE SELECT (email_verified_at) ON users FROM janus_worker")
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE user_notification_prefs_id_seq FROM janus_app")
    op.execute("REVOKE SELECT ON user_notification_prefs FROM janus_worker")
    op.execute("REVOKE SELECT, INSERT, UPDATE, DELETE ON user_notification_prefs FROM janus_app")
    op.drop_table("user_notification_prefs")
