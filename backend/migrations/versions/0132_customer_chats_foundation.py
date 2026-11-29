"""Customer chats, phase 1 (docs/plans/customer-chats.md): one timeline, an owner for every chat,
collaborators, statuses, opt-out and a live event feed.

- whatsapp_connections: the CRM workspace the number feeds, what to do when a known customer's
  leads are all closed, keyword rules and the person told when nobody can take a chat.
- whatsapp_conversations: the lead and workspace the chat belongs to; Open / Pending / Snoozed /
  Closed (with a reason); when the customer opted out; when it was last assigned.
- whatsapp_messages: internal notes and system events share the timeline. They are stored with
  status 'internal', which the send queue never claims, and a check ties the two together, so a
  note can never be sent to the customer. The old conversation_notes rows move in as notes.
- conversation_members: collaborators. chat_agent_status: available / busy / away and a cap on open
  chats, which routing respects.
- chat_events: an append-only feed (one row per change, written by triggers so no code path can
  forget) that the browser stream replays from its last id. Each insert sends a NOTIFY so every API
  instance wakes at once.
- claim_snoozed_chat(): the worker wakes snoozed chats when their time comes.

Revision ID: 0132
Revises: 0131
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0132"
down_revision: str = "0131"
branch_labels = None
depends_on = None


def _tenant_table(name: str) -> None:
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_only ON {name} "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )


def upgrade() -> None:
    # The number: which workspace it feeds and how it routes.
    op.add_column("whatsapp_connections", sa.Column("crm_id", sa.BigInteger))
    op.create_foreign_key(
        "fk_whatsapp_connections_crm", "whatsapp_connections", "crm_workspaces", ["crm_id"], ["id"]
    )
    op.add_column(
        "whatsapp_connections",
        sa.Column("closed_lead_rule", sa.String(10), nullable=False, server_default="new"),
    )
    op.create_check_constraint(
        "ck_whatsapp_connections_closed_lead_rule",
        "whatsapp_connections",
        "closed_lead_rule IN ('new', 'reopen')",
    )
    op.add_column(
        "whatsapp_connections",
        sa.Column(
            "assign_rules",
            sa.dialects.postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "whatsapp_connections",
        sa.Column("fallback_user_id", sa.BigInteger, sa.ForeignKey("users.id")),
    )

    # The chat: its lead, workspace and lifecycle.
    for column in (
        sa.Column("lead_id", sa.BigInteger),
        sa.Column("crm_id", sa.BigInteger, sa.ForeignKey("crm_workspaces.id")),
        sa.Column("snoozed_until", sa.DateTime(timezone=True)),
        sa.Column("closed_reason", sa.String(30)),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("opted_out_at", sa.DateTime(timezone=True)),
        sa.Column("assigned_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("whatsapp_conversations", column)
    op.create_foreign_key(
        "fk_whatsapp_conversations_lead",
        "whatsapp_conversations",
        "leads",
        ["lead_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute(
        "UPDATE whatsapp_conversations SET status = 'closed', closed_reason = 'resolved', "
        "closed_at = now() WHERE status NOT IN ('open', 'pending', 'snoozed', 'closed')"
    )
    op.execute(
        "UPDATE whatsapp_conversations SET closed_reason = 'resolved', closed_at = now() "
        "WHERE status = 'closed' AND closed_reason IS NULL"
    )
    # Existing chats: the customer's newest lead and its workspace.
    op.execute(
        """UPDATE whatsapp_conversations c SET lead_id = (
             SELECT l.id FROM leads l
             WHERE l.tenant_id = c.tenant_id AND l.contact_id = c.contact_id
             ORDER BY l.id DESC LIMIT 1)"""
    )
    op.execute(
        """UPDATE whatsapp_conversations c
           SET crm_id = (SELECT l.crm_id FROM leads l WHERE l.id = c.lead_id),
               assigned_at = CASE WHEN c.assigned_user_id IS NOT NULL THEN now() END"""
    )
    op.create_check_constraint(
        "ck_whatsapp_conversations_status",
        "whatsapp_conversations",
        "status IN ('open', 'pending', 'snoozed', 'closed')",
    )
    op.create_check_constraint(
        "ck_whatsapp_conversations_snooze",
        "whatsapp_conversations",
        "(status = 'snoozed') = (snoozed_until IS NOT NULL)",
    )
    op.create_index(
        "ix_whatsapp_conversations_queue",
        "whatsapp_conversations",
        ["tenant_id", "status", "assigned_user_id"],
    )
    op.create_index(
        "ix_whatsapp_conversations_snoozed",
        "whatsapp_conversations",
        ["snoozed_until"],
        postgresql_where=sa.text("status = 'snoozed'"),
    )

    # Notes and system events in the same timeline, never sendable.
    op.drop_constraint("whatsapp_messages_direction_check", "whatsapp_messages", type_="check")
    op.drop_constraint("whatsapp_messages_status_check", "whatsapp_messages", type_="check")
    op.create_check_constraint(
        "whatsapp_messages_direction_check",
        "whatsapp_messages",
        "direction IN ('inbound', 'outbound', 'note', 'system')",
    )
    op.create_check_constraint(
        "whatsapp_messages_status_check",
        "whatsapp_messages",
        "status IN ('received', 'queued', 'sending', 'accepted', 'sent', "
        "'delivered', 'read', 'failed', 'unknown', 'internal')",
    )
    op.create_check_constraint(
        "ck_whatsapp_messages_internal_never_sent",
        "whatsapp_messages",
        "(direction IN ('note', 'system')) = (status = 'internal')",
    )
    op.execute(
        """INSERT INTO whatsapp_messages
             (tenant_id, connection_id, conversation_id, direction, kind, body, payload,
              sender_id, status, created_at)
           SELECT n.tenant_id, c.connection_id, n.conversation_id, 'note', 'note', n.body,
                  '{"mentions": []}'::jsonb, n.user_id, 'internal', n.created_at
           FROM conversation_notes n
           JOIN whatsapp_conversations c
             ON c.id = n.conversation_id AND c.tenant_id = n.tenant_id"""
    )
    op.drop_table("conversation_notes")

    op.create_table(
        "conversation_members",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column(
            "conversation_id",
            sa.BigInteger,
            sa.ForeignKey("whatsapp_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("added_by", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("conversation_id", "user_id", name="uq_conversation_members"),
    )
    op.create_index(
        "ix_conversation_members_user", "conversation_members", ["tenant_id", "user_id"]
    )
    _tenant_table("conversation_members")

    op.create_table(
        "chat_agent_status",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="available"),
        sa.Column("max_open", sa.Integer, nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", "user_id", name="uq_chat_agent_status"),
        sa.CheckConstraint("status IN ('available', 'busy', 'away')", name="ck_chat_agent_status"),
        sa.CheckConstraint("max_open BETWEEN 0 AND 500", name="ck_chat_agent_max_open"),
    )
    _tenant_table("chat_agent_status")

    op.create_table(
        "chat_events",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column("conversation_id", sa.BigInteger, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_chat_events_feed", "chat_events", ["tenant_id", "id"])
    _tenant_table("chat_events")
    op.execute(
        """CREATE FUNCTION public.chat_event() RETURNS trigger
      LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
      DECLARE
        v_tenant bigint;
        v_conv bigint;
        v_kind text;
      BEGIN
        IF TG_OP = 'DELETE' THEN
          v_tenant := OLD.tenant_id; v_conv := OLD.conversation_id; v_kind := 'members';
        ELSIF TG_TABLE_NAME = 'whatsapp_messages' THEN
          v_tenant := NEW.tenant_id; v_conv := NEW.conversation_id; v_kind := 'message';
        ELSIF TG_TABLE_NAME = 'conversation_members' THEN
          v_tenant := NEW.tenant_id; v_conv := NEW.conversation_id; v_kind := 'members';
        ELSE
          v_tenant := NEW.tenant_id; v_conv := NEW.id; v_kind := 'conversation';
        END IF;
        INSERT INTO public.chat_events (tenant_id, conversation_id, kind)
        VALUES (v_tenant, v_conv, v_kind);
        PERFORM pg_notify('janus_chats', v_tenant::text);
        RETURN NULL;
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER chat_event_message AFTER INSERT OR UPDATE OF status ON whatsapp_messages "
        "FOR EACH ROW EXECUTE FUNCTION public.chat_event()"
    )
    op.execute(
        "CREATE TRIGGER chat_event_conversation AFTER INSERT OR UPDATE ON whatsapp_conversations "
        "FOR EACH ROW EXECUTE FUNCTION public.chat_event()"
    )
    op.execute(
        "CREATE TRIGGER chat_event_members AFTER INSERT OR DELETE ON conversation_members "
        "FOR EACH ROW EXECUTE FUNCTION public.chat_event()"
    )

    for table in ("conversation_members", "chat_agent_status", "chat_events"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO janus_app")
    op.execute("GRANT SELECT, INSERT ON conversation_members, chat_events TO janus_worker")
    op.execute("GRANT SELECT ON chat_agent_status, crm_members, crm_workspaces TO janus_worker")
    # Names for the timeline ("Assigned to Neha"); only these two columns, nothing else of users.
    op.execute("GRANT SELECT (id, name) ON users TO janus_worker")

    op.execute(
        """CREATE FUNCTION public.claim_snoozed_chat()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT c.id, c.tenant_id FROM public.whatsapp_conversations c
      WHERE c.status = 'snoozed' AND c.snoozed_until <= now()
      ORDER BY c.snoozed_until LIMIT 1 FOR UPDATE SKIP LOCKED
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_snoozed_chat() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_snoozed_chat() TO janus_worker")
    # The feed is for live updates and short reconnects, not history: a day is plenty.
    op.execute(
        """CREATE FUNCTION public.prune_chat_events() RETURNS integer
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH gone AS (DELETE FROM public.chat_events WHERE created_at < now() - interval '1 day'
                    RETURNING 1)
      SELECT count(*)::integer FROM gone
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.prune_chat_events() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.prune_chat_events() TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE SELECT (id, name) ON users FROM janus_worker")
    op.execute("DROP FUNCTION IF EXISTS public.prune_chat_events()")
    op.execute("DROP FUNCTION IF EXISTS public.claim_snoozed_chat()")
    op.execute("DROP TRIGGER IF EXISTS chat_event_members ON conversation_members")
    op.execute("DROP TRIGGER IF EXISTS chat_event_conversation ON whatsapp_conversations")
    op.execute("DROP TRIGGER IF EXISTS chat_event_message ON whatsapp_messages")
    op.execute("DROP FUNCTION IF EXISTS public.chat_event()")
    op.drop_table("chat_events")
    op.drop_table("chat_agent_status")
    op.drop_table("conversation_members")
    op.create_table(
        "conversation_notes",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False, index=True),
        sa.Column("conversation_id", sa.BigInteger, nullable=False, index=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("body", sa.String(4000), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.execute(
        """INSERT INTO conversation_notes (tenant_id, conversation_id, user_id, body, created_at)
           SELECT tenant_id, conversation_id, sender_id, left(body, 4000), created_at
           FROM whatsapp_messages WHERE direction = 'note' AND sender_id IS NOT NULL"""
    )
    op.execute("DELETE FROM whatsapp_messages WHERE direction IN ('note', 'system')")
    op.drop_constraint(
        "ck_whatsapp_messages_internal_never_sent", "whatsapp_messages", type_="check"
    )
    op.drop_constraint("whatsapp_messages_status_check", "whatsapp_messages", type_="check")
    op.drop_constraint("whatsapp_messages_direction_check", "whatsapp_messages", type_="check")
    op.create_check_constraint(
        "whatsapp_messages_direction_check",
        "whatsapp_messages",
        "direction IN ('inbound', 'outbound')",
    )
    op.create_check_constraint(
        "whatsapp_messages_status_check",
        "whatsapp_messages",
        "status IN ('received', 'queued', 'sending', 'accepted', 'sent', "
        "'delivered', 'read', 'failed', 'unknown')",
    )
    op.drop_index("ix_whatsapp_conversations_snoozed", "whatsapp_conversations")
    op.drop_index("ix_whatsapp_conversations_queue", "whatsapp_conversations")
    op.drop_constraint("ck_whatsapp_conversations_snooze", "whatsapp_conversations", type_="check")
    op.drop_constraint("ck_whatsapp_conversations_status", "whatsapp_conversations", type_="check")
    op.drop_constraint("fk_whatsapp_conversations_lead", "whatsapp_conversations")
    for column in (
        "assigned_at",
        "opted_out_at",
        "closed_at",
        "closed_reason",
        "snoozed_until",
        "crm_id",
        "lead_id",
    ):
        op.drop_column("whatsapp_conversations", column)
    op.drop_column("whatsapp_connections", "fallback_user_id")
    op.drop_column("whatsapp_connections", "assign_rules")
    op.drop_constraint(
        "ck_whatsapp_connections_closed_lead_rule", "whatsapp_connections", type_="check"
    )
    op.drop_column("whatsapp_connections", "closed_lead_rule")
    op.drop_constraint("fk_whatsapp_connections_crm", "whatsapp_connections")
    op.drop_column("whatsapp_connections", "crm_id")
