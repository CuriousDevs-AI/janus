"""Personal calendar sync, a private calendar feed, and booking links.

- calendar_connections: one Google Calendar or Outlook / Microsoft 365 calendar per person and
  company. Tokens are encrypted (like plugin credentials); sync_cursor is Google's nextSyncToken or
  Microsoft's whole deltaLink; next_sync_at / failures drive the worker's backoff.
- calendar_busy: busy blocks read from that calendar (times only, no titles), used for booking.
- calendar_event_links: which calendar event mirrors which Janus meeting or call.
- calendar_jobs: "push activity 42 to its calendar", one waiting job per activity (like crm_jobs).
- calendar_feeds: a person's secret ICS feed (only the token's sha256 is stored; revocable).
- booking_pages, bookings, booking_attempts: public booking links, what was booked, and the
  public form's rate limit.
- notification_events may carry kind 'booking' (added to whatever kinds exist when this runs).
- SECURITY DEFINER lookups for the public side (feed token, booking slug, manage token) and the
  worker's claims.

Revision ID: 0340
Revises: 0350
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0340"
down_revision: str = "0350"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "calendar_connections",
    "calendar_busy",
    "calendar_event_links",
    "calendar_jobs",
    "calendar_feeds",
    "booking_pages",
    "bookings",
    "booking_attempts",
)


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True)


def _tenant() -> sa.Column:
    return sa.Column(
        "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )


def _ts(name: str, *, default: bool = False, nullable: bool = True) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if default else None,
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "calendar_connections",
        _id(),
        _tenant(),
        sa.Column(
            "user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("account_email", sa.String(320), nullable=False, server_default=""),
        sa.Column("credentials_encrypted", sa.Text, nullable=False),
        _ts("access_expires_at"),
        sa.Column("status", sa.String(20), nullable=False, server_default="connected"),
        sa.Column("last_error", sa.String(300), nullable=False, server_default=""),
        sa.Column("sync_cursor", sa.Text),
        _ts("sync_window_end"),
        _ts("last_synced_at"),
        _ts("next_sync_at", default=True, nullable=False),
        sa.Column("failures", sa.SmallInteger, nullable=False, server_default="0"),
        _ts("created_at", default=True, nullable=False),
        sa.CheckConstraint("provider IN ('google', 'microsoft')", name="ck_calendar_conn_provider"),
        sa.CheckConstraint(
            "status IN ('connected', 'reconnect', 'error')", name="ck_calendar_conn_status"
        ),
        sa.UniqueConstraint("tenant_id", "user_id", name="uq_calendar_conn_person"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_calendar_conn_tenant_id"),
    )
    op.create_index("ix_calendar_conn_due", "calendar_connections", ["next_sync_at"])
    op.create_table(
        "calendar_busy",
        _id(),
        _tenant(),
        sa.Column(
            "connection_id",
            sa.BigInteger,
            sa.ForeignKey("calendar_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_id", sa.Text, nullable=False),
        _ts("starts_at", nullable=False),
        _ts("ends_at", nullable=False),
        sa.UniqueConstraint("connection_id", "external_id", name="uq_calendar_busy_event"),
    )
    op.create_index(
        "ix_calendar_busy_when", "calendar_busy", ["tenant_id", "connection_id", "starts_at"]
    )
    op.create_table(
        "calendar_event_links",
        _id(),
        _tenant(),
        sa.Column("activity_id", sa.BigInteger, nullable=False),
        sa.Column(
            "connection_id",
            sa.BigInteger,
            sa.ForeignKey("calendar_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_id", sa.Text, nullable=False),
        sa.Column("synced_hash", sa.String(64), nullable=False, server_default=""),
        _ts("synced_at", default=True, nullable=False),
        sa.UniqueConstraint("tenant_id", "activity_id", "connection_id", name="uq_calendar_link"),
    )
    op.create_table(
        "calendar_jobs",
        _id(),
        _tenant(),
        sa.Column("activity_id", sa.BigInteger, nullable=False),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(200), nullable=False, server_default=""),
        _ts("requested_at", default=True, nullable=False),
        _ts("available_at", default=True, nullable=False),
        sa.UniqueConstraint("tenant_id", "activity_id", name="uq_calendar_jobs_one_waiting"),
    )
    op.create_index("ix_calendar_jobs_due", "calendar_jobs", ["available_at", "id"])
    op.create_table(
        "calendar_feeds",
        _id(),
        _tenant(),
        sa.Column(
            "user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        _ts("created_at", default=True, nullable=False),
        _ts("last_used_at"),
        _ts("revoked_at"),
    )
    op.create_index(
        "uq_calendar_feeds_live",
        "calendar_feeds",
        ["tenant_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "booking_pages",
        _id(),
        _tenant(),
        sa.Column("slug", sa.String(40), nullable=False, unique=True),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("crm_id", sa.BigInteger, sa.ForeignKey("crm_workspaces.id")),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("description", sa.String(1000), nullable=False, server_default=""),
        sa.Column(
            "durations",
            postgresql.ARRAY(sa.Integer),
            nullable=False,
            server_default="{30}",
        ),
        sa.Column("timezone", sa.String(60), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("working_hours", postgresql.JSONB, nullable=False),
        sa.Column("buffer_before", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("buffer_after", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("min_notice_minutes", sa.Integer, nullable=False, server_default="120"),
        sa.Column("max_days_ahead", sa.SmallInteger, nullable=False, server_default="30"),
        sa.Column("questions", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("location_kind", sa.String(20), nullable=False, server_default="phone"),
        sa.Column("location_detail", sa.String(500), nullable=False, server_default=""),
        sa.Column(
            "team_member_ids",
            postgresql.ARRAY(sa.BigInteger),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("rr_cursor", sa.Integer, nullable=False, server_default="-1"),
        sa.Column("whatsapp_template_id", sa.BigInteger),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        _ts("window_at"),
        sa.Column("window_gets", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id")),
        _ts("created_at", default=True, nullable=False),
        _ts("updated_at", default=True, nullable=False),
        _ts("archived_at"),
        sa.CheckConstraint(
            "location_kind IN ('phone', 'meet', 'office')", name="ck_booking_pages_location"
        ),
        sa.CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{3,39}$'", name="ck_booking_pages_slug"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_booking_pages_tenant_id"),
    )
    op.create_table(
        "bookings",
        _id(),
        _tenant(),
        sa.Column("page_id", sa.BigInteger, nullable=False),
        sa.Column("assigned_to", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("lead_id", sa.BigInteger),
        sa.Column("contact_id", sa.BigInteger),
        sa.Column("activity_id", sa.BigInteger),
        _ts("starts_at", nullable=False),
        _ts("ends_at", nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("phone", sa.String(16)),
        sa.Column("email", sa.String(320)),
        sa.Column("requirement", sa.String(2000), nullable=False, server_default=""),
        sa.Column("status", sa.String(20), nullable=False, server_default="confirmed"),
        sa.Column("manage_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("email_status", sa.String(30), nullable=False, server_default="skipped"),
        sa.Column("whatsapp_status", sa.String(40), nullable=False, server_default="skipped"),
        sa.Column("reschedule_count", sa.Integer, nullable=False, server_default="0"),
        _ts("created_at", default=True, nullable=False),
        _ts("cancelled_at"),
        sa.CheckConstraint("status IN ('confirmed', 'cancelled')", name="ck_bookings_status"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "page_id"],
            ["booking_pages.tenant_id", "booking_pages.id"],
            ondelete="CASCADE",
            name="fk_bookings_page",
        ),
    )
    op.create_index("ix_bookings_page_start", "bookings", ["tenant_id", "page_id", "starts_at"])
    op.create_table(
        "booking_attempts",
        _id(),
        _tenant(),
        sa.Column("page_id", sa.BigInteger, nullable=False),
        sa.Column("ip_hash", sa.String(64), nullable=False),
        _ts("created_at", default=True, nullable=False),
    )
    op.create_index(
        "ix_booking_attempts_recent", "booking_attempts", ["tenant_id", "page_id", "created_at"]
    )

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )

    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON calendar_connections TO janus_app")
    op.execute("GRANT SELECT, DELETE ON calendar_busy TO janus_app")
    op.execute("GRANT SELECT ON calendar_event_links TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON calendar_jobs TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON calendar_feeds TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON booking_pages TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON bookings TO janus_app")
    op.execute("GRANT SELECT, INSERT, DELETE ON booking_attempts TO janus_app")
    op.execute("GRANT SELECT, UPDATE ON calendar_connections TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON calendar_busy TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON calendar_event_links TO janus_worker")
    op.execute("GRANT SELECT, UPDATE, DELETE ON calendar_jobs TO janus_worker")

    # A new notification kind, added to whichever kinds exist now (other changes may add theirs).
    op.execute(
        """DO $$
      DECLARE kinds text;
      BEGIN
        SELECT string_agg(DISTINCT quote_literal(m[1]), ', ') INTO kinds
          FROM pg_constraint c,
               regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_]+)''', 'g') AS m
         WHERE c.conname = 'ck_notification_events_kind';
        EXECUTE 'ALTER TABLE notification_events DROP CONSTRAINT ck_notification_events_kind';
        EXECUTE 'ALTER TABLE notification_events ADD CONSTRAINT ck_notification_events_kind '
             || 'CHECK (kind IN (' || kinds || ', ''booking''))';
      END $$"""
    )

    # --- Public lookups: a token or slug finds its company, then RLS applies -------------------
    op.execute(
        """CREATE FUNCTION public.calendar_feed_owner(hashed_token text)
      RETURNS TABLE(tenant_id bigint, user_id bigint)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT f.tenant_id, f.user_id FROM public.calendar_feeds f
       WHERE f.token_hash = hashed_token AND f.revoked_at IS NULL
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.booking_page_tenant(page_slug text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT p.tenant_id FROM public.booking_pages p
       WHERE p.slug = page_slug AND p.active AND p.archived_at IS NULL
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.booking_manage_tenant(hashed_token text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT b.tenant_id FROM public.bookings b WHERE b.manage_hash = hashed_token
    $$"""
    )
    # --- The worker's claims -------------------------------------------------------------------
    op.execute(
        """CREATE FUNCTION public.claim_calendar_jobs(max_rows integer)
      RETURNS TABLE(id bigint, tenant_id bigint, activity_id bigint, attempts smallint,
                    requested_at timestamptz)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH first AS (
        SELECT j.tenant_id FROM public.calendar_jobs j
         WHERE j.available_at <= now()
         ORDER BY j.available_at, j.id LIMIT 1 FOR UPDATE SKIP LOCKED
      ), picked AS (
        SELECT j.id FROM public.calendar_jobs j JOIN first f ON j.tenant_id = f.tenant_id
         WHERE j.available_at <= now()
         ORDER BY j.available_at, j.id LIMIT max_rows FOR UPDATE OF j SKIP LOCKED
      )
      UPDATE public.calendar_jobs c
         SET attempts = c.attempts + 1,
             available_at = now() + make_interval(mins => least(360, 2 ^ (c.attempts + 1))::int)
        FROM picked p
       WHERE c.id = p.id
      RETURNING c.id, c.tenant_id, c.activity_id, c.attempts, c.requested_at
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.claim_calendar_sync()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH picked AS (
        SELECT c.id FROM public.calendar_connections c
         WHERE c.status = 'connected' AND c.next_sync_at <= now()
         ORDER BY c.next_sync_at, c.id LIMIT 1 FOR UPDATE SKIP LOCKED
      )
      UPDATE public.calendar_connections c
         SET next_sync_at = now() + interval '10 minutes'
        FROM picked p
       WHERE c.id = p.id
      RETURNING c.id, c.tenant_id
    $$"""
    )
    for fn in (
        "calendar_feed_owner(text)",
        "booking_page_tenant(text)",
        "booking_manage_tenant(text)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{fn} TO janus_app")
    for fn in ("claim_calendar_jobs(integer)", "claim_calendar_sync()"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{fn} TO janus_worker")


def downgrade() -> None:
    for fn in (
        "claim_calendar_sync()",
        "claim_calendar_jobs(integer)",
        "booking_manage_tenant(text)",
        "booking_page_tenant(text)",
        "calendar_feed_owner(text)",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS public.{fn}")
    op.execute("DELETE FROM notification_events WHERE kind = 'booking'")
    op.execute(
        """DO $$
      DECLARE kinds text;
      BEGIN
        SELECT string_agg(DISTINCT quote_literal(m[1]), ', ') INTO kinds
          FROM pg_constraint c,
               regexp_matches(pg_get_constraintdef(c.oid), '''([a-z_]+)''', 'g') AS m
         WHERE c.conname = 'ck_notification_events_kind' AND m[1] <> 'booking';
        EXECUTE 'ALTER TABLE notification_events DROP CONSTRAINT ck_notification_events_kind';
        EXECUTE 'ALTER TABLE notification_events ADD CONSTRAINT ck_notification_events_kind '
             || 'CHECK (kind IN (' || kinds || '))';
      END $$"""
    )
    # Dropping the tables removes every grant this migration gave on them.
    for table in reversed(TABLES):
        op.drop_table(table)
