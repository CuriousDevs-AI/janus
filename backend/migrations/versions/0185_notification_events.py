"""Notifications for CRM & Sales: what happened that this person should know about.

notification_events holds one row per person told: a lead was given to you, a customer opened or
answered your quote. Each row is the recipient's alone: only they can read it or mark it read
(not the owner, not an admin). Anyone working in the company may write one for a colleague, since
the person who assigns a lead is not the one told. The worker sends each new row to the
recipient's browsers once (pushed_at), through claim_notification_push(), so a slow push service
never holds up the request that made it.

Revision ID: 0185
Revises: 0151
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0185"
down_revision: str = "0151"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = "'lead_assigned', 'quote_viewed', 'quote_accepted', 'quote_declined'"
OWN = "tenant_id = app_tenant() AND user_id = app_user()"


def upgrade() -> None:
    op.create_table(
        "notification_events",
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
        sa.Column("actor_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("record_id", sa.BigInteger),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.String(300), nullable=False, server_default=""),
        sa.Column("link", sa.String(300), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("pushed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(f"kind IN ({KINDS})", name="ck_notification_events_kind"),
        sa.CheckConstraint("link LIKE '/%' AND link NOT LIKE '//%'", name="ck_notification_link"),
    )
    op.create_index(
        "ix_notification_events_person",
        "notification_events",
        ["tenant_id", "user_id", sa.text("id DESC")],
    )
    op.create_index(
        "ix_notification_events_unpushed",
        "notification_events",
        ["id"],
        postgresql_where=sa.text("pushed_at IS NULL"),
    )
    op.execute("ALTER TABLE notification_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE notification_events FORCE ROW LEVEL SECURITY")
    # Read and marked read only by the person told.
    op.execute(f"CREATE POLICY own_read ON notification_events FOR SELECT USING ({OWN})")
    op.execute(
        f"CREATE POLICY own_mark ON notification_events FOR UPDATE USING ({OWN}) WITH CHECK ({OWN})"
    )
    # Written for a colleague by whoever (or whatever: a source, the customer's link) caused it.
    op.execute(
        "CREATE POLICY tenant_write ON notification_events FOR INSERT "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON notification_events TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE notification_events_id_seq TO janus_app")
    # The worker captures leads from sources (and rotates them), so it writes them too.
    op.execute("GRANT INSERT ON notification_events TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE notification_events_id_seq TO janus_worker")
    op.execute(
        """CREATE FUNCTION public.claim_notification_push()
      RETURNS TABLE(id bigint, tenant_id bigint, user_id bigint, kind varchar, title varchar,
                    body varchar, link varchar, created_at timestamptz)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.notification_events n SET pushed_at = now()
      WHERE n.id = (
        SELECT p.id FROM public.notification_events p WHERE p.pushed_at IS NULL
        ORDER BY p.id LIMIT 1 FOR UPDATE SKIP LOCKED
      )
      RETURNING n.id, n.tenant_id, n.user_id, n.kind, n.title, n.body, n.link, n.created_at
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_notification_push() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_notification_push() TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_notification_push()")
    op.drop_table("notification_events")
