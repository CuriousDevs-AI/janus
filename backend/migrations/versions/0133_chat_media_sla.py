"""Customer chats, phase 3: media, replies, reactions, phone-app echoes, reply targets (SLA),
auto-reassign on no reply, and send retries with back-off.

- chat_media: one stored file per attachment, inbound (downloaded by the worker right away, as
  Meta's links expire) or outbound (uploaded by an agent). claim_chat_media() hands the worker
  the next inbound file to fetch.
- whatsapp_messages: reply_to_id (the message quoted), media_id, reactions ({"customer": "👍",
  "team": "🙏"}), source ('janus' or 'phone' for messages typed in the WhatsApp Business app),
  attempts and retry_at for back-off when Meta says slow down.
- whatsapp_connections: first-reply and next-reply targets and the no-reply reassign time.
- whatsapp_conversations: awaiting_since (the customer is waiting since), sla_due_at, when the
  overdue alert went, when it was last reassigned, and whether anyone has replied yet.
- claim_whatsapp_message() now waits for retry_at; claim_unanswered_chat() and claim_sla_breach()
  feed the timers.

Revision ID: 0133
Revises: 0132
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0133"
down_revision: str = "0132"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_media",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column(
            "conversation_id",
            sa.BigInteger,
            sa.ForeignKey("whatsapp_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("direction", sa.String(10), nullable=False),
        sa.Column("provider_media_id", sa.String(200)),
        sa.Column("mime_type", sa.String(120), nullable=False, server_default=""),
        sa.Column("filename", sa.String(255), nullable=False, server_default=""),
        sa.Column("size_bytes", sa.BigInteger),
        sa.Column("sha256", sa.String(64)),
        sa.Column("storage_key", sa.String(500)),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("error_code", sa.String(60)),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("uploaded_by", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("direction IN ('inbound', 'outbound')", name="ck_chat_media_direction"),
        sa.CheckConstraint(
            "status IN ('pending', 'stored', 'failed')", name="ck_chat_media_status"
        ),
    )
    op.create_index(
        "ix_chat_media_pending",
        "chat_media",
        ["id"],
        postgresql_where=sa.text("status = 'pending' AND direction = 'inbound'"),
    )
    op.execute("ALTER TABLE chat_media ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE chat_media FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON chat_media "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON chat_media TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON chat_media TO janus_worker")

    for column in (
        sa.Column("reply_to_id", sa.BigInteger, sa.ForeignKey("whatsapp_messages.id")),
        sa.Column("media_id", sa.BigInteger, sa.ForeignKey("chat_media.id")),
        sa.Column(
            "reactions",
            sa.dialects.postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("source", sa.String(10), nullable=False, server_default="janus"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("retry_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("whatsapp_messages", column)
    op.create_check_constraint(
        "ck_whatsapp_messages_source", "whatsapp_messages", "source IN ('janus', 'phone')"
    )
    # Reactions change a message in place; the live feed should carry that too.
    op.execute("DROP TRIGGER IF EXISTS chat_event_message ON whatsapp_messages")
    op.execute(
        "CREATE TRIGGER chat_event_message AFTER INSERT OR UPDATE OF status, reactions, media_id "
        "ON whatsapp_messages FOR EACH ROW EXECUTE FUNCTION public.chat_event()"
    )

    for column in (
        sa.Column("sla_first_minutes", sa.Integer),
        sa.Column("sla_next_minutes", sa.Integer),
        sa.Column("reassign_minutes", sa.Integer),
    ):
        op.add_column("whatsapp_connections", column)
    op.create_check_constraint(
        "ck_whatsapp_connections_timers",
        "whatsapp_connections",
        "COALESCE(sla_first_minutes, 1) BETWEEN 1 AND 10080 "
        "AND COALESCE(sla_next_minutes, 1) BETWEEN 1 AND 10080 "
        "AND COALESCE(reassign_minutes, 1) BETWEEN 1 AND 1440",
    )
    for column in (
        sa.Column("awaiting_since", sa.DateTime(timezone=True)),
        sa.Column("sla_due_at", sa.DateTime(timezone=True)),
        sa.Column("sla_alerted_at", sa.DateTime(timezone=True)),
        sa.Column("reassigned_at", sa.DateTime(timezone=True)),
        sa.Column("first_replied_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("whatsapp_conversations", column)
    op.create_index(
        "ix_whatsapp_conversations_awaiting",
        "whatsapp_conversations",
        ["awaiting_since"],
        postgresql_where=sa.text("awaiting_since IS NOT NULL"),
    )

    op.execute(
        """CREATE OR REPLACE FUNCTION public.claim_whatsapp_message()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT m.id, m.tenant_id FROM public.whatsapp_messages m
      WHERE (m.status = 'queued' AND (m.retry_at IS NULL OR m.retry_at <= now()))
        OR (m.status = 'sending' AND m.started_at < now() - interval '2 minutes')
      ORDER BY m.id LIMIT 1 FOR UPDATE SKIP LOCKED
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.claim_chat_media()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT m.id, m.tenant_id FROM public.chat_media m
      WHERE m.status = 'pending' AND m.direction = 'inbound'
      ORDER BY m.id LIMIT 1 FOR UPDATE SKIP LOCKED
    $$"""
    )
    # A waiting customer whose person has not answered within the number's reassign time.
    # After a reassign the next person gets the same time again.
    op.execute(
        """CREATE FUNCTION public.claim_unanswered_chat()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT c.id, c.tenant_id FROM public.whatsapp_conversations c
      JOIN public.whatsapp_connections w
        ON w.connection_id = c.connection_id AND w.tenant_id = c.tenant_id
      WHERE c.status = 'open' AND c.assigned_user_id IS NOT NULL
        AND c.awaiting_since IS NOT NULL AND w.reassign_minutes IS NOT NULL
        AND GREATEST(c.awaiting_since, COALESCE(c.reassigned_at, c.awaiting_since))
            + make_interval(mins => w.reassign_minutes) <= now()
      ORDER BY c.awaiting_since LIMIT 1 FOR UPDATE OF c SKIP LOCKED
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.claim_sla_breach()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT c.id, c.tenant_id FROM public.whatsapp_conversations c
      WHERE c.status IN ('open', 'pending') AND c.sla_due_at <= now()
        AND c.awaiting_since IS NOT NULL
        AND (c.sla_alerted_at IS NULL OR c.sla_alerted_at < c.awaiting_since)
      ORDER BY c.sla_due_at LIMIT 1 FOR UPDATE SKIP LOCKED
    $$"""
    )
    for name in ("claim_chat_media", "claim_unanswered_chat", "claim_sla_breach"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{name}() TO janus_worker")


def downgrade() -> None:
    for name in ("claim_sla_breach", "claim_unanswered_chat", "claim_chat_media"):
        op.execute(f"DROP FUNCTION IF EXISTS public.{name}()")
    op.execute(
        """CREATE OR REPLACE FUNCTION public.claim_whatsapp_message()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT m.id, m.tenant_id FROM public.whatsapp_messages m
      WHERE m.status = 'queued'
        OR (m.status = 'sending' AND m.started_at < now() - interval '2 minutes')
      ORDER BY m.id LIMIT 1 FOR UPDATE SKIP LOCKED
    $$"""
    )
    op.drop_index("ix_whatsapp_conversations_awaiting", "whatsapp_conversations")
    for column in (
        "first_replied_at",
        "reassigned_at",
        "sla_alerted_at",
        "sla_due_at",
        "awaiting_since",
    ):
        op.drop_column("whatsapp_conversations", column)
    op.drop_constraint("ck_whatsapp_connections_timers", "whatsapp_connections", type_="check")
    for column in ("reassign_minutes", "sla_next_minutes", "sla_first_minutes"):
        op.drop_column("whatsapp_connections", column)
    op.execute("DROP TRIGGER IF EXISTS chat_event_message ON whatsapp_messages")
    op.execute(
        "CREATE TRIGGER chat_event_message AFTER INSERT OR UPDATE OF status ON whatsapp_messages "
        "FOR EACH ROW EXECUTE FUNCTION public.chat_event()"
    )
    op.drop_constraint("ck_whatsapp_messages_source", "whatsapp_messages", type_="check")
    for column in ("retry_at", "attempts", "source", "reactions", "media_id", "reply_to_id"):
        op.drop_column("whatsapp_messages", column)
    op.drop_table("chat_media")
