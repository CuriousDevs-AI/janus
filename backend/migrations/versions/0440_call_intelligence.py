"""Calls: recordings fetched from cloud telephony, transcribed, summarised and measured.

call_intel_settings  one row per company: transcription on or off, which calls (all, or connected
                     ones over N seconds), the spoken language hint, the summary language
                     (English or Hinglish), how long audio is kept (the transcript stays), the
                     trackers (words to count, in Hindi and English spellings) and whether in-app
                     browser calls may be recorded.
call_recordings      one call's recording: where the provider keeps it (never shown), where it
                     stands (waiting, fetching, transcribing, summarising, done, failed and the
                     honest skipped states), the audio in the file store, the transcript segments
                     with timestamps and speakers, the summary and the insights.

claim_call_recording() hands the worker its next recording; due_call_audio_purges(n) lists audio
past what each company keeps it for.

Revision ID: 0440
Revises: 0420
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0440"
down_revision: str = "0420"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = (
    "waiting",
    "fetching",
    "transcribing",
    "summarizing",
    "done",
    "failed",
    "no_ai_key",
    "unreachable",
    "no_link",
    "off",
    "skipped",
)


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True))


def upgrade() -> None:
    op.create_table(
        "call_intel_settings",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("which_calls", sa.String(10), nullable=False, server_default="connected"),
        sa.Column("min_seconds", sa.SmallInteger, nullable=False, server_default="30"),
        sa.Column("language", sa.String(10), nullable=False, server_default="auto"),
        sa.Column("summary_language", sa.String(10), nullable=False, server_default="en"),
        sa.Column("keep_audio_days", sa.SmallInteger),
        sa.Column("record_browser_calls", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("trackers", JSONB, nullable=False, server_default="[]"),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", name="uq_call_intel_settings_tenant"),
        sa.CheckConstraint(
            "which_calls IN ('all', 'connected')", name="ck_call_intel_settings_which"
        ),
        sa.CheckConstraint("min_seconds BETWEEN 0 AND 3600", name="ck_call_intel_settings_min"),
        sa.CheckConstraint("language IN ('auto', 'hi', 'en')", name="ck_call_intel_settings_lang"),
        sa.CheckConstraint(
            "summary_language IN ('en', 'hinglish')", name="ck_call_intel_settings_summary_lang"
        ),
        sa.CheckConstraint(
            "keep_audio_days IS NULL OR keep_audio_days BETWEEN 1 AND 3650",
            name="ck_call_intel_settings_keep",
        ),
    )
    op.create_table(
        "call_recordings",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "activity_id",
            sa.BigInteger,
            sa.ForeignKey("crm_activities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("contact_id", sa.BigInteger, sa.ForeignKey("contacts.id", ondelete="CASCADE")),
        sa.Column("lead_id", sa.BigInteger),
        sa.Column("deal_id", sa.BigInteger),
        sa.Column("agent_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("plugin_connection_id", sa.BigInteger),
        sa.Column("provider", sa.String(30), nullable=False, server_default=""),
        sa.Column("source", sa.String(10), nullable=False, server_default="telephony"),
        sa.Column("direction", sa.String(10)),
        sa.Column("answered", sa.Boolean),
        sa.Column("call_seconds", sa.Integer),
        # The provider's link to the recording: used by the worker only, never shown.
        sa.Column("source_url", sa.Text),
        sa.Column("source_ref", sa.String(500)),
        sa.Column("status", sa.String(20), nullable=False, server_default="waiting"),
        sa.Column("reason", sa.String(300)),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        _stamp("claimed_at"),
        sa.Column("storage_key", sa.String(255)),
        sa.Column("mime_type", sa.String(100)),
        sa.Column("size_bytes", sa.BigInteger),
        sa.Column("audio_seconds", sa.Integer),
        sa.Column("channels", sa.SmallInteger),
        _stamp("audio_deleted_at"),
        sa.Column("language", sa.String(20)),
        sa.Column("segments", JSONB),
        sa.Column("speaker_method", sa.String(12)),
        sa.Column("summary", JSONB),
        sa.Column("insights", JSONB),
        sa.Column("stt_provider", sa.String(30)),
        sa.Column("stt_model", sa.String(80)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        _stamp("finished_at"),
        sa.UniqueConstraint("tenant_id", "activity_id", name="uq_call_recordings_activity"),
        sa.CheckConstraint(
            "status IN (" + ", ".join(f"'{s}'" for s in STATUSES) + ")",
            name="ck_call_recordings_status",
        ),
        sa.CheckConstraint("source IN ('telephony', 'browser')", name="ck_call_recordings_source"),
        sa.CheckConstraint(
            "speaker_method IS NULL OR speaker_method IN ('channels', 'estimated', 'none')",
            name="ck_call_recordings_speakers",
        ),
    )
    op.create_index("ix_call_recordings_contact", "call_recordings", ["tenant_id", "contact_id"])
    op.create_index("ix_call_recordings_lead", "call_recordings", ["tenant_id", "lead_id"])
    op.create_index(
        "ix_call_recordings_due",
        "call_recordings",
        ["available_at", "id"],
        postgresql_where=sa.text(
            "status IN ('waiting', 'fetching', 'transcribing', 'summarizing')"
        ),
    )
    op.create_index(
        "ix_call_recordings_audio",
        "call_recordings",
        ["tenant_id", "finished_at"],
        postgresql_where=sa.text("storage_key IS NOT NULL"),
    )

    for table in ("call_intel_settings", "call_recordings"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} USING (tenant_id = app_tenant()) "
            "WITH CHECK (tenant_id = app_tenant())"
        )
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON call_intel_settings TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON call_recordings TO janus_app")
    # The worker files a call (a new recording row, as the call arrives), then fetches and
    # transcribes it; it reads each company's settings.
    op.execute("GRANT SELECT ON call_intel_settings TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE ON call_recordings TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE call_recordings_id_seq TO janus_worker")

    # The next recording to work on: waiting, or mid-way and quiet for 15 minutes (a worker that
    # stopped). The worker gives up after a few tries and says why.
    op.execute(
        """CREATE FUNCTION public.claim_call_recording()
      RETURNS TABLE(id bigint, tenant_id bigint, attempts smallint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.call_recordings r
         SET claimed_at = now(), attempts = r.attempts + 1
       WHERE r.id = (
         SELECT x.id FROM public.call_recordings x
          WHERE x.status IN ('waiting', 'fetching', 'transcribing', 'summarizing')
            AND x.available_at <= now()
            AND (x.claimed_at IS NULL OR x.claimed_at < now() - interval '15 minutes')
          ORDER BY x.available_at, x.id LIMIT 1 FOR UPDATE SKIP LOCKED)
      RETURNING r.id, r.tenant_id, r.attempts
    $$"""
    )
    # Audio older than its company keeps it (the transcript and summary stay).
    op.execute(
        """CREATE FUNCTION public.due_call_audio_purges(n integer)
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT r.id, r.tenant_id FROM public.call_recordings r
        JOIN public.call_intel_settings s ON s.tenant_id = r.tenant_id
       WHERE r.storage_key IS NOT NULL AND s.keep_audio_days IS NOT NULL
         AND coalesce(r.finished_at, r.created_at)
             < now() - make_interval(days => s.keep_audio_days)
       ORDER BY r.id LIMIT greatest(1, least(n, 200))
    $$"""
    )
    for name in ("claim_call_recording()", "due_call_audio_purges(integer)"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{name} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{name} TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.due_call_audio_purges(integer)")
    op.execute("DROP FUNCTION IF EXISTS public.claim_call_recording()")
    op.drop_table("call_recordings")
    op.drop_table("call_intel_settings")
