"""Email open and click tracking for emails Janus sends to customers.

One row per email that leaves the chat outbox with tracking on (crm_email_tracking): which
message, customer, lead, deal and sender it was, what sent it (a person in Chats, a sequence step,
a workflow, a quote), and what came back: opens and clicks, with the opens a machine may have
made (Apple Mail Privacy Protection, Gmail's image proxy, security scanners) counted apart.
Each tracked link is its own row (crm_email_tracking_links), so a click goes only to the address
stored here, never to one taken from the request.

The send worker (janus_worker) writes the rows just before the email goes out and reads the
company's tracking switch (business_settings, category "email_tracking"). Opens and clicks are
written by the public pixel and link endpoints under the company's row security (janus_app).

Contacts gain email_tracking_opt_out: a customer who asked not to be tracked gets plain emails.
Notifications gain the kind "email_engaged" (a customer opened or clicked your email).

Revision ID: 0330
Revises: 0320
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0330"
down_revision: str = "0320"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT = "tenant_id = app_tenant()"
OLD_KINDS = (
    "'lead_assigned', 'quote_viewed', 'quote_accepted', 'quote_declined', "
    "'automation', 'workflow_approval'"
)
NEW_KINDS = OLD_KINDS + ", 'email_engaged'"


def _tenant_table(name: str) -> None:
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_rows ON {name} USING ({TENANT}) WITH CHECK ({TENANT})")


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True))


def upgrade() -> None:
    op.create_table(
        "crm_email_tracking",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "message_id",
            sa.BigInteger,
            sa.ForeignKey("whatsapp_messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("conversation_id", sa.BigInteger),
        sa.Column("contact_id", sa.BigInteger),
        sa.Column("lead_id", sa.BigInteger),
        sa.Column("deal_id", sa.BigInteger),
        sa.Column("sender_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("notify_user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("sequence_id", sa.BigInteger),
        sa.Column("step_index", sa.Integer),
        sa.Column("workflow_id", sa.BigInteger),
        sa.Column("template_id", sa.BigInteger),
        sa.Column("quote_id", sa.BigInteger),
        sa.Column("subject", sa.String(500), nullable=False, server_default=""),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("automatic_open_count", sa.Integer, nullable=False, server_default="0"),
        _stamp("first_opened_at"),
        _stamp("last_opened_at"),
        _stamp("first_human_open_at"),
        sa.Column("last_open_agent", sa.String(20)),
        sa.Column("click_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("automatic_click_count", sa.Integer, nullable=False, server_default="0"),
        _stamp("first_clicked_at"),
        _stamp("last_clicked_at"),
        _stamp("notified_at"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "source IN ('manual', 'sequence', 'workflow', 'quote', 'automation')",
            name="ck_crm_email_tracking_source",
        ),
        sa.CheckConstraint(
            "category IN ('sales', 'transactional')", name="ck_crm_email_tracking_category"
        ),
        sa.CheckConstraint(
            "open_count >= automatic_open_count AND automatic_open_count >= 0 "
            "AND click_count >= automatic_click_count AND automatic_click_count >= 0",
            name="ck_crm_email_tracking_counts",
        ),
        sa.UniqueConstraint("tenant_id", "message_id", name="uq_crm_email_tracking_message"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_crm_email_tracking_tenant_id"),
    )
    for column in ("lead_id", "deal_id", "contact_id", "sequence_id", "template_id"):
        op.create_index(
            f"ix_crm_email_tracking_{column}",
            "crm_email_tracking",
            ["tenant_id", column],
            postgresql_where=sa.text(f"{column} IS NOT NULL"),
        )
    op.create_table(
        "crm_email_tracking_links",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("tracking_id", sa.BigInteger, nullable=False),
        sa.Column("position", sa.SmallInteger, nullable=False),
        sa.Column("url", sa.String(2000), nullable=False),
        sa.Column("label", sa.String(200), nullable=False, server_default=""),
        sa.Column("click_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("automatic_click_count", sa.Integer, nullable=False, server_default="0"),
        _stamp("first_clicked_at"),
        _stamp("last_clicked_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "tracking_id"],
            ["crm_email_tracking.tenant_id", "crm_email_tracking.id"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("url ~* '^https?://'", name="ck_crm_email_tracking_links_http"),
        sa.UniqueConstraint(
            "tenant_id", "tracking_id", "position", name="uq_crm_email_tracking_links_position"
        ),
    )
    _tenant_table("crm_email_tracking")
    _tenant_table("crm_email_tracking_links")
    for table in ("crm_email_tracking", "crm_email_tracking_links"):
        # The public pixel and link endpoints (and the team's screens) read and count.
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO janus_app")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO janus_app")
        # The send worker writes the row and its links just before the email goes out.
        op.execute(f"GRANT SELECT, INSERT ON {table} TO janus_worker")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO janus_worker")
    # The send worker reads the company's tracking switch (category "email_tracking").
    op.execute("GRANT SELECT ON business_settings TO janus_worker")

    op.add_column(
        "contacts",
        sa.Column("email_tracking_opt_out", sa.Boolean, nullable=False, server_default=sa.false()),
    )

    op.execute("ALTER TABLE notification_events DROP CONSTRAINT ck_notification_events_kind")
    op.execute(
        "ALTER TABLE notification_events ADD CONSTRAINT ck_notification_events_kind "
        f"CHECK (kind IN ({NEW_KINDS}))"
    )


def downgrade() -> None:
    # The table is forced under row-level security even for its owner; lifted for this pass.
    op.execute("ALTER TABLE notification_events NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM notification_events WHERE kind = 'email_engaged'")
    op.execute("ALTER TABLE notification_events FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE notification_events DROP CONSTRAINT ck_notification_events_kind")
    op.execute(
        "ALTER TABLE notification_events ADD CONSTRAINT ck_notification_events_kind "
        f"CHECK (kind IN ({OLD_KINDS}))"
    )
    op.drop_column("contacts", "email_tracking_opt_out")
    op.execute("REVOKE SELECT ON business_settings FROM janus_worker")
    for table in ("crm_email_tracking_links", "crm_email_tracking"):
        op.execute(f"REVOKE USAGE, SELECT ON SEQUENCE {table}_id_seq FROM janus_worker")
        op.execute(f"REVOKE SELECT, INSERT ON {table} FROM janus_worker")
        op.execute(f"REVOKE USAGE, SELECT ON SEQUENCE {table}_id_seq FROM janus_app")
        op.execute(f"REVOKE SELECT, INSERT, UPDATE ON {table} FROM janus_app")
    op.drop_table("crm_email_tracking_links")
    op.drop_table("crm_email_tracking")
