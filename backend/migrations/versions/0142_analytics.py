"""CRM Analytics: the history honest time figures need, and indexes for date filters.

- chat_waits: one row per time a customer waits for an answer on a chat (WhatsApp or email).
  The chat code keeps only the current wait on the conversation (awaiting_since, sla_due_at) and
  overwrites it, so response times cannot be read back from it. A trigger on
  whatsapp_conversations records each wait as it starts, when it is answered and when the chat is
  closed with the customer still waiting; a trigger on whatsapp_messages notes who answered
  (a person, or only an automatic message). Backfilled from the messages already stored.
- leads.first_touched_at / first_touch_kind / first_touched_by: when someone first reached the
  lead: the first message a person sent on the lead's chat or email thread, or the first call,
  meeting or email logged as done on the lead. Automatic messages and activities do not count.
  Kept by triggers, backfilled from history.
- crm_lead_stage_history: each change of a lead's stage, so "ever qualified" can be counted for a
  lead later lost. Kept by a trigger on leads; backfilled from the audit log.
- Indexes so each period filter is a range scan on the date column, not a scan of every row.

Revision ID: 0142
Revises: 0141
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0142"
down_revision: str = "0141"
branch_labels = None
depends_on = None

# A message a person typed: sent from Janus by a signed-in member (not by a workflow), or typed in
# the WhatsApp Business phone app. Everything else outbound is automatic.
_PHONE = "m.source = 'phone'"
_MEMBER = "m.sender_id IS NOT NULL AND COALESCE(m.client_key, '') NOT LIKE 'wf:%'"
HUMAN_MESSAGE = f"({_PHONE} OR ({_MEMBER}))"

INDEXES = [
    ("ix_leads_tenant_created", "leads", "(tenant_id, created_at)", None),
    ("ix_leads_tenant_owner", "leads", "(tenant_id, owner_id)", None),
    ("ix_leads_tenant_lost_at", "leads", "(tenant_id, lost_at)", "lost_at IS NOT NULL"),
    ("ix_deals_tenant_lost_at", "deals", "(tenant_id, lost_at)", "stage = 'lost'"),
    (
        "ix_deals_tenant_open_close",
        "deals",
        "(tenant_id, expected_close_at)",
        "stage NOT IN ('won', 'lost')",
    ),
    (
        "ix_crm_activities_tenant_completed",
        "crm_activities",
        "(tenant_id, completed_at)",
        "deleted_at IS NULL",
    ),
    ("ix_deal_history_tenant_field_at", "crm_deal_history", "(tenant_id, field, changed_at)", None),
    ("ix_wa_conv_tenant_assigned", "whatsapp_conversations", "(tenant_id, assigned_user_id)", None),
]


def _tenant_table(name: str) -> None:
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_only ON {name} "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )


def upgrade() -> None:
    for name, table, columns, where in INDEXES:
        clause = f" WHERE {where}" if where else ""
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {columns}{clause}")

    # ── Speed to lead ──
    op.add_column("leads", sa.Column("first_touched_at", sa.DateTime(timezone=True)))
    op.add_column("leads", sa.Column("first_touch_kind", sa.String(10)))
    op.add_column("leads", sa.Column("first_touched_by", sa.BigInteger, sa.ForeignKey("users.id")))
    op.create_check_constraint(
        "ck_leads_first_touch_kind",
        "leads",
        "first_touch_kind IS NULL OR first_touch_kind IN ('chat', 'email', 'call', 'meeting')",
    )

    # ── Chat waits ──
    op.create_table(
        "chat_waits",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column(
            "conversation_id",
            sa.BigInteger,
            sa.ForeignKey("whatsapp_conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("connection_id", sa.BigInteger, nullable=False),
        sa.Column("channel", sa.String(10), nullable=False, server_default="whatsapp"),
        sa.Column("crm_id", sa.BigInteger),
        sa.Column("lead_id", sa.BigInteger),
        # 'first': nobody had answered this chat before; 'next': a later message after a reply.
        sa.Column("kind", sa.String(5), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sla_due_at", sa.DateTime(timezone=True)),
        # Who the chat was with while the customer waited (kept current until it is answered).
        sa.Column("assigned_user_id", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("answered_at", sa.DateTime(timezone=True)),
        sa.Column("answered_by", sa.BigInteger, sa.ForeignKey("users.id")),
        # 'human' once a person's message is matched; NULL while unanswered.
        sa.Column("answered_via", sa.String(10)),
        # The first automatic message (a workflow) sent while the customer waited.
        sa.Column("auto_replied_at", sa.DateTime(timezone=True)),
        sa.Column("closed_unanswered_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("kind IN ('first', 'next')", name="ck_chat_waits_kind"),
        sa.CheckConstraint(
            "answered_via IS NULL OR answered_via IN ('human')", name="ck_chat_waits_via"
        ),
        sa.UniqueConstraint("conversation_id", "started_at", name="uq_chat_waits_start"),
    )
    op.create_index("ix_chat_waits_tenant_started", "chat_waits", ["tenant_id", "started_at"])
    op.create_index(
        "ix_chat_waits_open",
        "chat_waits",
        ["tenant_id", "started_at"],
        postgresql_where=sa.text("answered_at IS NULL"),
    )
    _tenant_table("chat_waits")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON chat_waits TO janus_app")
    # The worker sends workflow messages and closes chats, which fire the triggers below.
    op.execute("GRANT SELECT, INSERT, UPDATE ON chat_waits TO janus_worker")

    # ── Lead stage history ──
    op.create_table(
        "crm_lead_stage_history",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("lead_id", sa.BigInteger, nullable=False),
        sa.Column("from_stage", sa.String(30)),
        sa.Column("to_stage", sa.String(30), nullable=False),
        sa.Column("changed_by", sa.BigInteger),
        sa.Column(
            "changed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            ["leads.tenant_id", "leads.id"],
            ondelete="CASCADE",
            name="fk_lead_stage_history_lead",
        ),
    )
    op.create_index(
        "ix_lead_stage_history_lead", "crm_lead_stage_history", ["tenant_id", "lead_id"]
    )
    _tenant_table("crm_lead_stage_history")
    op.execute("GRANT SELECT, INSERT, DELETE ON crm_lead_stage_history TO janus_app")
    op.execute("GRANT SELECT, INSERT ON crm_lead_stage_history TO janus_worker")
    # The worker emails the sales reports, which read split credit, deal stage history and quotes.
    # crm_quotes is the worker's through 0139. goals: a rep's monthly target in the report email.
    op.execute("GRANT SELECT ON crm_deal_splits, crm_deal_history, goals TO janus_worker")

    _backfill()
    _triggers()


def _backfill() -> None:
    # Lead stages, from the audit log ("lead.updated" with from_stage and to_stage).
    op.execute(
        """INSERT INTO crm_lead_stage_history (tenant_id, lead_id, from_stage, to_stage, changed_by,
                                            changed_at)
        SELECT a.tenant_id, l.id, a.details->>'from_stage', a.details->>'to_stage', a.user_id,
               a.created_at
        FROM audit_log a
        JOIN leads l ON l.tenant_id = a.tenant_id AND l.id = (a.details->>'lead_id')::bigint
        WHERE a.action = 'lead.updated' AND a.details ? 'to_stage'
          AND (a.details->>'lead_id') ~ '^[0-9]+$'"""
    )

    # Customer waits, from the stored messages. Each person's reply closes the wait that the
    # customer's messages since the last reply opened; automatic messages do not.
    op.execute(
        f"""WITH m AS (
          SELECT m.tenant_id, m.conversation_id, m.created_at, m.id, m.sender_id,
                 CASE WHEN m.direction = 'inbound' THEN 'in'
                      WHEN {HUMAN_MESSAGE} THEN 'human' ELSE 'auto' END AS k
          FROM whatsapp_messages m WHERE m.direction IN ('inbound', 'outbound')
        ), g AS (
          SELECT *, count(*) FILTER (WHERE k = 'human') OVER (
            PARTITION BY conversation_id ORDER BY created_at, id ROWS UNBOUNDED PRECEDING) AS grp
          FROM m
        ), starts AS (
          SELECT tenant_id, conversation_id, grp, min(created_at) AS started_at
          FROM g WHERE k = 'in' GROUP BY tenant_id, conversation_id, grp
        ), answers AS (
          SELECT DISTINCT ON (conversation_id, grp) conversation_id, grp - 1 AS grp,
                 created_at AS answered_at, sender_id
          FROM g WHERE k = 'human' ORDER BY conversation_id, grp, created_at, id
        ), autos AS (
          SELECT g.conversation_id, g.grp, min(g.created_at) AS at
          FROM g JOIN starts s ON s.conversation_id = g.conversation_id AND s.grp = g.grp
          WHERE g.k = 'auto' AND g.created_at >= s.started_at
          GROUP BY g.conversation_id, g.grp
        )
        INSERT INTO chat_waits (tenant_id, conversation_id, connection_id, channel, crm_id, lead_id,
                                kind, started_at, sla_due_at, assigned_user_id, answered_at,
                                answered_by, answered_via, auto_replied_at, closed_unanswered_at)
        SELECT s.tenant_id, s.conversation_id, c.connection_id, COALESCE(w.channel, 'whatsapp'),
               c.crm_id, c.lead_id,
               CASE WHEN s.grp = 0 THEN 'first' ELSE 'next' END,
               s.started_at,
               s.started_at + make_interval(mins => CASE WHEN s.grp = 0 THEN w.sla_first_minutes
                                                         ELSE w.sla_next_minutes END),
               COALESCE(a.sender_id, c.assigned_user_id), a.answered_at, a.sender_id,
               CASE WHEN a.answered_at IS NOT NULL THEN 'human' END,
               au.at,
               CASE WHEN a.answered_at IS NULL AND c.status = 'closed' THEN c.closed_at END
        FROM starts s
        JOIN whatsapp_conversations c ON c.id = s.conversation_id
        LEFT JOIN whatsapp_connections w
          ON w.connection_id = c.connection_id AND w.tenant_id = c.tenant_id
        LEFT JOIN answers a ON a.conversation_id = s.conversation_id AND a.grp = s.grp
        LEFT JOIN autos au ON au.conversation_id = s.conversation_id AND au.grp = s.grp
        ON CONFLICT (conversation_id, started_at) DO NOTHING"""
    )

    # First touch on each lead: the earliest person-sent message on its thread or completed call,
    # meeting or email logged on it, at or after the lead came in.
    op.execute(
        f"""WITH touches AS (
          SELECT c.tenant_id, c.lead_id, m.created_at AS at,
                 CASE WHEN w.channel = 'email' THEN 'email' ELSE 'chat' END AS kind,
                 m.sender_id AS by
          FROM whatsapp_messages m
          JOIN whatsapp_conversations c ON c.id = m.conversation_id
          LEFT JOIN whatsapp_connections w
            ON w.connection_id = c.connection_id AND w.tenant_id = c.tenant_id
          WHERE m.direction = 'outbound' AND c.lead_id IS NOT NULL AND {HUMAN_MESSAGE}
          UNION ALL
          SELECT a.tenant_id, a.lead_id, a.completed_at, a.kind, a.completed_by
          FROM crm_activities a
          WHERE a.lead_id IS NOT NULL AND a.completed_at IS NOT NULL AND a.deleted_at IS NULL
            AND a.kind IN ('call', 'meeting', 'email') AND a.source IN ('manual', 'follow_up')
        ), firsts AS (
          SELECT DISTINCT ON (t.lead_id) t.lead_id, t.tenant_id, t.at, t.kind, t.by
          FROM touches t JOIN leads l ON l.id = t.lead_id AND l.tenant_id = t.tenant_id
          WHERE t.at >= l.created_at
          ORDER BY t.lead_id, t.at
        )
        UPDATE leads l SET first_touched_at = f.at, first_touch_kind = f.kind,
                           first_touched_by = f.by
        FROM firsts f WHERE l.id = f.lead_id AND l.tenant_id = f.tenant_id"""
    )


def _triggers() -> None:
    # The conversation's wait changed: a wait starts, is answered, is closed unanswered, or moves
    # to someone else while it lasts.
    op.execute(
        """CREATE FUNCTION public.analytics_chat_wait() RETURNS trigger
      LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
      DECLARE
        v_channel text;
      BEGIN
        IF NEW.awaiting_since IS NOT NULL
           AND (TG_OP = 'INSERT' OR OLD.awaiting_since IS DISTINCT FROM NEW.awaiting_since) THEN
          SELECT w.channel INTO v_channel FROM public.whatsapp_connections w
          WHERE w.connection_id = NEW.connection_id AND w.tenant_id = NEW.tenant_id;
          INSERT INTO public.chat_waits (tenant_id, conversation_id, connection_id, channel, crm_id,
                                         lead_id, kind, started_at, sla_due_at, assigned_user_id)
          VALUES (NEW.tenant_id, NEW.id, NEW.connection_id, COALESCE(v_channel, 'whatsapp'),
                  NEW.crm_id, NEW.lead_id,
                  CASE WHEN NEW.first_replied_at IS NULL THEN 'first' ELSE 'next' END,
                  NEW.awaiting_since, NEW.sla_due_at, NEW.assigned_user_id)
          ON CONFLICT (conversation_id, started_at) DO NOTHING;
        END IF;
        IF TG_OP = 'UPDATE' THEN
          IF OLD.awaiting_since IS NOT NULL AND NEW.awaiting_since IS NULL THEN
            UPDATE public.chat_waits SET answered_at = COALESCE(answered_at, now())
            WHERE conversation_id = NEW.id AND answered_at IS NULL;
          END IF;
          IF NEW.awaiting_since IS NOT NULL AND NEW.status = 'closed'
             AND OLD.status IS DISTINCT FROM 'closed' THEN
            UPDATE public.chat_waits SET closed_unanswered_at = now()
            WHERE conversation_id = NEW.id AND answered_at IS NULL
              AND closed_unanswered_at IS NULL;
          END IF;
          IF NEW.awaiting_since IS NOT NULL
             AND NEW.assigned_user_id IS DISTINCT FROM OLD.assigned_user_id THEN
            UPDATE public.chat_waits SET assigned_user_id = NEW.assigned_user_id
            WHERE conversation_id = NEW.id AND answered_at IS NULL;
          END IF;
          IF NEW.sla_due_at IS NOT NULL AND NEW.sla_due_at IS DISTINCT FROM OLD.sla_due_at THEN
            UPDATE public.chat_waits SET sla_due_at = NEW.sla_due_at
            WHERE conversation_id = NEW.id AND started_at = NEW.awaiting_since;
          END IF;
        END IF;
        RETURN NULL;
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER analytics_chat_wait AFTER INSERT OR UPDATE OF awaiting_since, sla_due_at, "
        "status, assigned_user_id ON whatsapp_conversations "
        "FOR EACH ROW EXECUTE FUNCTION public.analytics_chat_wait()"
    )

    # A message went out: a person's message answers the wait it falls in (whichever of this
    # trigger and the conversation's runs first) and may be the lead's first touch; an automatic
    # one is noted on the wait.
    op.execute(
        f"""CREATE FUNCTION public.analytics_chat_reply() RETURNS trigger
      LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
      DECLARE
        v_wait bigint;
        v_lead bigint;
        v_channel text;
        m public.whatsapp_messages := NEW;
      BEGIN
        IF NEW.direction <> 'outbound' THEN
          RETURN NULL;
        END IF;
        IF {HUMAN_MESSAGE} THEN
          SELECT id INTO v_wait FROM public.chat_waits
          WHERE conversation_id = NEW.conversation_id AND started_at <= NEW.created_at
            AND answered_via IS NULL
          ORDER BY started_at DESC LIMIT 1;
          IF v_wait IS NOT NULL THEN
            UPDATE public.chat_waits
            SET answered_at = LEAST(COALESCE(answered_at, NEW.created_at), NEW.created_at),
                answered_by = NEW.sender_id, answered_via = 'human',
                assigned_user_id = COALESCE(NEW.sender_id, assigned_user_id)
            WHERE id = v_wait;
          END IF;
          SELECT c.lead_id, w.channel INTO v_lead, v_channel
          FROM public.whatsapp_conversations c
          LEFT JOIN public.whatsapp_connections w
            ON w.connection_id = c.connection_id AND w.tenant_id = c.tenant_id
          WHERE c.id = NEW.conversation_id;
          IF v_lead IS NOT NULL THEN
            UPDATE public.leads
            SET first_touched_at = NEW.created_at,
                first_touch_kind = CASE WHEN v_channel = 'email' THEN 'email' ELSE 'chat' END,
                first_touched_by = NEW.sender_id
            WHERE id = v_lead AND created_at <= NEW.created_at
              AND (first_touched_at IS NULL OR first_touched_at > NEW.created_at);
          END IF;
        ELSE
          UPDATE public.chat_waits SET auto_replied_at = NEW.created_at
          WHERE conversation_id = NEW.conversation_id AND answered_at IS NULL
            AND auto_replied_at IS NULL AND started_at <= NEW.created_at;
        END IF;
        RETURN NULL;
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER analytics_chat_reply AFTER INSERT ON whatsapp_messages "
        "FOR EACH ROW EXECUTE FUNCTION public.analytics_chat_reply()"
    )

    # A call, meeting or email logged as done on a lead by a person.
    op.execute(
        """CREATE FUNCTION public.analytics_activity_touch() RETURNS trigger
      LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
      BEGIN
        IF NEW.lead_id IS NOT NULL AND NEW.completed_at IS NOT NULL AND NEW.deleted_at IS NULL
           AND NEW.kind IN ('call', 'meeting', 'email') AND NEW.source IN ('manual', 'follow_up')
        THEN
          UPDATE public.leads
          SET first_touched_at = NEW.completed_at, first_touch_kind = NEW.kind,
              first_touched_by = NEW.completed_by
          WHERE tenant_id = NEW.tenant_id AND id = NEW.lead_id AND created_at <= NEW.completed_at
            AND (first_touched_at IS NULL OR first_touched_at > NEW.completed_at);
        END IF;
        RETURN NULL;
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER analytics_activity_touch AFTER INSERT OR UPDATE OF completed_at "
        "ON crm_activities FOR EACH ROW EXECUTE FUNCTION public.analytics_activity_touch()"
    )

    op.execute(
        """CREATE FUNCTION public.analytics_lead_stage() RETURNS trigger
      LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
      BEGIN
        IF TG_OP = 'INSERT' OR OLD.stage IS DISTINCT FROM NEW.stage THEN
          INSERT INTO public.crm_lead_stage_history (tenant_id, lead_id, from_stage, to_stage,
                                                     changed_by)
          VALUES (NEW.tenant_id, NEW.id, CASE WHEN TG_OP = 'UPDATE' THEN OLD.stage END, NEW.stage,
                  app_user());
        END IF;
        RETURN NULL;
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER analytics_lead_stage AFTER INSERT OR UPDATE OF stage ON leads "
        "FOR EACH ROW EXECUTE FUNCTION public.analytics_lead_stage()"
    )


def downgrade() -> None:
    for trigger, table, function in (
        ("analytics_lead_stage", "leads", "analytics_lead_stage"),
        ("analytics_activity_touch", "crm_activities", "analytics_activity_touch"),
        ("analytics_chat_reply", "whatsapp_messages", "analytics_chat_reply"),
        ("analytics_chat_wait", "whatsapp_conversations", "analytics_chat_wait"),
    ):
        op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
        op.execute(f"DROP FUNCTION IF EXISTS public.{function}()")
    op.execute("REVOKE SELECT ON crm_deal_splits, crm_deal_history, goals FROM janus_worker")
    op.drop_table("crm_lead_stage_history")
    op.drop_table("chat_waits")
    op.drop_constraint("ck_leads_first_touch_kind", "leads", type_="check")
    for column in ("first_touched_by", "first_touch_kind", "first_touched_at"):
        op.drop_column("leads", column)
    for name, _table, _columns, _where in reversed(INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
