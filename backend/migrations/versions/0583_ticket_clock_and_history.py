"""A support ticket has a due time, and keeps its notes, replies and history

The time left on a ticket was a fixed number on one person's screen, so it never ran out. The
server now keeps when a ticket was opened, when it is due, when it was solved and whether anyone
was told it is late; and, in support_ticket_entries, its notes, replies and each step taken.
Tickets on file get the time they were opened from the audit log, else the start of that day.
Nobody is told now about those already late: the screens show them.
"""

import sqlalchemy as sa
from alembic import op

revision = "0583"
down_revision = "0582"


def _kinds(keep: str, extra: str) -> str:
    """Rebuilds the kinds check from the kinds it holds now (`keep` filters them), plus `extra`."""
    return f"""DO $$
      DECLARE kinds text;
      BEGIN
        SELECT string_agg(DISTINCT quote_literal(m[1]), ', ') INTO kinds
          FROM pg_constraint c,
               regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_]+)''', 'g') AS m
         WHERE c.conname = 'ck_notification_events_kind' {keep};
        EXECUTE 'ALTER TABLE notification_events DROP CONSTRAINT ck_notification_events_kind';
        EXECUTE 'ALTER TABLE notification_events ADD CONSTRAINT ck_notification_events_kind '
             || 'CHECK (kind IN (' || kinds || '{extra}))';
      END $$"""


def upgrade() -> None:
    for name in ("opened_at", "due_at", "resolved_at", "late_alerted_at", "updated_at"):
        op.add_column("support_tickets", sa.Column(name, sa.DateTime(timezone=True)))
    op.execute(
        """
        UPDATE support_tickets t SET opened_at = coalesce(
            (SELECT min(a.created_at) FROM audit_log a
              WHERE a.tenant_id = t.tenant_id AND a.action = 'support.ticket_created'
                AND a.details->>'ticket' = t.number
                AND a.created_at >= t.raised_on::timestamp AT TIME ZONE 'Asia/Kolkata'
                                    - interval '1 day'
                AND a.created_at < t.raised_on::timestamp AT TIME ZONE 'Asia/Kolkata'
                                    + interval '2 days'),
            t.raised_on::timestamp AT TIME ZONE 'Asia/Kolkata')
        """
    )
    op.execute(
        """
        UPDATE support_tickets SET updated_at = opened_at, late_alerted_at = now(),
            due_at = opened_at + CASE priority WHEN 'urgent' THEN interval '1 hour'
                WHEN 'high' THEN interval '4 hours' ELSE interval '8 hours' END
        """
    )
    op.execute(
        "UPDATE support_tickets SET late_alerted_at = NULL"
        " WHERE due_at > now() AND status NOT IN ('resolved', 'closed')"
    )
    for name in ("opened_at", "due_at", "updated_at"):
        op.alter_column("support_tickets", name, nullable=False)
    op.create_index(
        "ix_support_tickets_due",
        "support_tickets",
        ["due_at"],
        postgresql_where=sa.text(
            "late_alerted_at IS NULL AND status NOT IN ('resolved', 'closed')"
        ),
    )
    op.create_table(
        "support_ticket_entries",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ticket_id",
            sa.BigInteger(),
            sa.ForeignKey("support_tickets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("via", sa.String(10)),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("author_id", sa.BigInteger(), sa.ForeignKey("users.id")),
        sa.Column("idempotency_key", sa.String(80)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "kind IN ('event', 'note', 'reply', 'solution')", name="ck_support_ticket_entries_kind"
        ),
        sa.CheckConstraint(
            "via IN ('email', 'phone', 'whatsapp', 'in_person')",
            name="ck_support_ticket_entries_via",
        ),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_support_ticket_entries_key"),
    )
    op.create_index(
        "ix_support_ticket_entries_ticket",
        "support_ticket_entries",
        ["tenant_id", "ticket_id", "id"],
    )
    op.execute("ALTER TABLE support_ticket_entries ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE support_ticket_entries FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_access ON support_ticket_entries "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    # UPDATE is for erasing a customer's details (support/privacy.py); no screen changes an entry.
    op.execute("GRANT SELECT, INSERT, UPDATE ON support_ticket_entries TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON support_ticket_entries TO janus_worker")
    op.execute("GRANT SELECT, UPDATE ON support_tickets TO janus_worker")
    op.execute(
        """CREATE FUNCTION public.claim_late_ticket()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT t.id, t.tenant_id FROM public.support_tickets t
      WHERE t.late_alerted_at IS NULL AND t.due_at <= now()
        AND t.status NOT IN ('resolved', 'closed')
      ORDER BY t.due_at LIMIT 1 FOR UPDATE SKIP LOCKED
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_late_ticket() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_late_ticket() TO janus_worker")
    op.execute(_kinds("", ", ''support_ticket''"))


def downgrade() -> None:
    op.execute("DELETE FROM notification_events WHERE kind = 'support_ticket'")
    op.execute(_kinds("AND m[1] <> 'support_ticket'", ""))
    op.execute("DROP FUNCTION public.claim_late_ticket()")
    op.drop_table("support_ticket_entries")
    op.drop_index("ix_support_tickets_due", table_name="support_tickets")
    for name in ("updated_at", "late_alerted_at", "resolved_at", "due_at", "opened_at"):
        op.drop_column("support_tickets", name)
