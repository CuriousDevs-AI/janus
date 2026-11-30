"""India DPDP Act 2023: a consent log for the people in the CRM, and their rights requests.

- crm_consent_events: every consent given or withdrawn, per person and purpose (marketing email,
  WhatsApp, calls, SMS), with where it came from, the privacy notice version shown and who
  recorded it. Never edited: the latest row per person and purpose is the current state.
- privacy_settings: one row per company: the Grievance Officer shown on the public request form,
  the retention note, how many days a request has (default 30), the notice version, and the
  public form's key and whether it is switched on.
- privacy_requests: a data principal's request (access, correction, erasure, grievance,
  nominee): who asked, how it was verified, the due date, status, assignee, notes and, for an
  erasure, what was changed and what was kept because the law requires it.
- contacts.erased_at: when a person's details were erased.
- privacy_form_tenant(key) and privacy_verify_tenant(hash): the public form and its email link
  find their company (SECURITY DEFINER, like the booking page); row security then applies.
- The worker records consent ticked on website forms and imports, so it may add consent events.

Revision ID: 0410
Revises: 0400
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0410"
down_revision: str = "0400"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TABLES = ("crm_consent_events", "privacy_settings", "privacy_requests")


def _tenant() -> sa.Column:
    return sa.Column(
        "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "crm_consent_events",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column("contact_id", sa.BigInteger, nullable=False),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("notice_version", sa.String(40), nullable=False, server_default=""),
        sa.Column("note", sa.String(300), nullable=False, server_default=""),
        sa.Column("recorded_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        _now("created_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "contact_id"],
            ["contacts.tenant_id", "contacts.id"],
            ondelete="CASCADE",
            name="fk_crm_consent_events_contact",
        ),
        sa.CheckConstraint(
            "purpose IN ('marketing_email', 'whatsapp', 'calls', 'sms')",
            name="ck_crm_consent_events_purpose",
        ),
        sa.CheckConstraint(
            "action IN ('granted', 'withdrawn')", name="ck_crm_consent_events_action"
        ),
        sa.CheckConstraint(
            "source IN ('web_form', 'whatsapp', 'import', 'booking_page', 'manual', "
            "'email_unsubscribe', 'privacy_request', 'lead_source')",
            name="ck_crm_consent_events_source",
        ),
    )
    op.create_index(
        "ix_crm_consent_events_person",
        "crm_consent_events",
        ["tenant_id", "contact_id", "purpose", "id"],
    )

    op.create_table(
        "privacy_settings",
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("grievance_name", sa.String(160), nullable=False, server_default=""),
        sa.Column("grievance_email", sa.String(320), nullable=False, server_default=""),
        sa.Column("retention_note", sa.String(2000), nullable=False, server_default=""),
        sa.Column("due_days", sa.SmallInteger, nullable=False, server_default="30"),
        sa.Column("notice_version", sa.String(40), nullable=False, server_default="v1"),
        sa.Column("public_key", sa.String(40), nullable=False, unique=True),
        sa.Column("public_enabled", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        _now("updated_at"),
        sa.CheckConstraint("due_days BETWEEN 1 AND 90", name="ck_privacy_settings_due_days"),
    )

    op.create_table(
        "privacy_requests",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("channel", sa.String(20), nullable=False, server_default="manual"),
        sa.Column("requester_name", sa.String(160), nullable=False, server_default=""),
        sa.Column("requester_email", sa.String(320), nullable=False, server_default=""),
        sa.Column("requester_phone", sa.String(20), nullable=False, server_default=""),
        sa.Column("details", sa.String(4000), nullable=False, server_default=""),
        sa.Column("contact_id", sa.BigInteger, nullable=True),
        sa.Column("verification", sa.String(20), nullable=False, server_default="unverified"),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verify_hash", sa.String(64), nullable=True, unique=True),
        sa.Column("verify_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("due_on", sa.Date, nullable=True),
        sa.Column("assignee_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        sa.Column("notes", JSONB, nullable=False, server_default="[]"),
        sa.Column("resolution", sa.String(2000), nullable=False, server_default=""),
        sa.Column("erasure", JSONB, nullable=True),
        sa.Column("ip_hash", sa.String(64), nullable=True),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        _now("created_at"),
        _now("updated_at"),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('access', 'correction', 'erasure', 'grievance', 'nominee')",
            name="ck_privacy_requests_kind",
        ),
        sa.CheckConstraint(
            "status IN ('awaiting_verification', 'open', 'in_progress', 'completed', 'rejected')",
            name="ck_privacy_requests_status",
        ),
        sa.CheckConstraint(
            "channel IN ('public_form', 'manual')", name="ck_privacy_requests_channel"
        ),
        sa.CheckConstraint(
            "verification IN ('unverified', 'email_verified', 'manually_verified')",
            name="ck_privacy_requests_verification",
        ),
    )
    op.create_index(
        "ix_privacy_requests_tenant_status", "privacy_requests", ["tenant_id", "status", "due_on"]
    )
    op.create_index(
        "ix_privacy_requests_tenant_ip", "privacy_requests", ["tenant_id", "ip_hash", "created_at"]
    )

    op.add_column("contacts", sa.Column("erased_at", sa.DateTime(timezone=True), nullable=True))

    for table in NEW_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )

    # The consent log is append-only for the app: a withdrawal is a new row, never an edit.
    op.execute("GRANT SELECT, INSERT ON crm_consent_events TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON privacy_settings, privacy_requests TO janus_app")
    op.execute("GRANT SELECT, INSERT ON crm_consent_events TO janus_worker")
    # The notice version in force is stamped on what the worker records.
    op.execute("GRANT SELECT ON privacy_settings TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_consent_events_id_seq TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE privacy_requests_id_seq TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_consent_events_id_seq TO janus_worker")

    # --- Public lookups: the form's key or the email link finds its company --------------------
    op.execute(
        """CREATE FUNCTION public.privacy_form_tenant(form_key text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT s.tenant_id FROM public.privacy_settings s
       WHERE s.public_key = form_key AND s.public_enabled
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.privacy_verify_tenant(hashed_token text) RETURNS bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT r.tenant_id FROM public.privacy_requests r WHERE r.verify_hash = hashed_token
    $$"""
    )
    for fn in ("privacy_form_tenant(text)", "privacy_verify_tenant(text)"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{fn} TO janus_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.privacy_verify_tenant(text)")
    op.execute("DROP FUNCTION IF EXISTS public.privacy_form_tenant(text)")
    op.drop_column("contacts", "erased_at")
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
