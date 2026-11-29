"""Plugins: connect an account once for the company, switch it on per CRM.

plugin_connections is one connected account (an IndiaMART login, a WhatsApp number, a Zapier
webhook); plugin_routes says where its records go, one row per CRM workspace it is switched on
for (pipeline, starting stage, who gets the leads, label, mapping, filters, what a repeat enquiry
does). source_connections stays the inbound endpoint (public key, receipts, raw events) and points
at its plugin connection; whatsapp_connections (numbers and inboxes) does too.

Every raw event now carries a snapshot of the route it arrived on (CRM, stage, owner rule,
repeat mode, label, mapping). Processing uses the snapshot, so a retry after someone switches the
source to another CRM still goes where the event was meant to go.

Backfill: every existing non-manual source, every number and inbox, and every Janus web form
becomes one plugin connection with one route to the CRM it feeds today (or the company's default
CRM), so nothing anyone set up stops working. A paused source becomes a disconnected account (its
door stays shut, as today) that an admin can reconnect from Plugins. Webhook providers that were
given a URL with ?token= keep it working (config.query_token); new ones send X-Janus-Token.

channel_connections, a second table for WhatsApp and email that only template submission read, is
folded in: Meta Cloud rows that real numbers do not already cover become numbers waiting for
their webhook check; the table is renamed channel_connections_legacy, read-only (nothing in the
app uses it any more), and kept until the move is verified.

Revision ID: 0152
Revises: 0151
"""

import json
import secrets
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0152"
down_revision: str = "0151"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CANONICAL = [
    {"rawField": key, "mapsTo": key}
    for key in ("name", "email", "phone", "company", "requirement", "campaign", "recording_url")
]

# The plugin a source row is, from how it connects (kind) and which provider preset it uses.
SOURCE_PLUGIN = """
  CASE
    WHEN s.kind = 'embed' THEN 'website_form'
    WHEN s.kind = 'api_key' THEN 'rest_api'
    WHEN s.kind = 'csv' THEN 'csv_import'
    WHEN s.kind = 'oauth' THEN
      CASE WHEN w.channel = 'email' THEN 'email_inbox' ELSE 'whatsapp' END
    WHEN s.preset = 'custom' THEN 'webhook'
    WHEN s.preset = 'google_ads_lead_form' THEN 'google_ads'
    ELSE s.preset
  END
"""


def _tenant_table(name: str) -> None:
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_only ON {name} USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO janus_app")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {name}_id_seq TO janus_app")
    op.execute(f"GRANT SELECT ON {name} TO janus_worker")


def upgrade() -> None:
    op.create_table(
        "plugin_connections",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("plugin", sa.String(40), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="connected"),
        sa.Column("credentials_encrypted", sa.Text),
        sa.Column("token_expires_at", sa.DateTime(timezone=True)),
        sa.Column("refresh_token_encrypted", sa.Text),
        sa.Column("config", sa.dialects.postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("last_event_at", sa.DateTime(timezone=True)),
        sa.Column("last_error_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(300)),
        sa.Column("health_checked_at", sa.DateTime(timezone=True)),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_plugin_connections_tenant_id"),
        sa.CheckConstraint(
            "status IN ('connected', 'needs_attention', 'disconnected')",
            name="ck_plugin_connections_status",
        ),
        sa.CheckConstraint("plugin ~ '^[a-z0-9_]{2,40}$'", name="ck_plugin_connections_plugin"),
    )
    op.create_index("ix_plugin_connections_tenant", "plugin_connections", ["tenant_id", "plugin"])
    _tenant_table("plugin_connections")
    # The worker notes the last failure in words on the account it came from.
    op.execute(
        "GRANT UPDATE (last_error, last_error_at, status) ON plugin_connections TO janus_worker"
    )

    op.create_table(
        "plugin_routes",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("connection_id", sa.BigInteger, nullable=False),
        sa.Column("workspace", sa.String(30), nullable=False, server_default="crm_sales"),
        # NULL: the company's default CRM, whichever that is when the lead arrives.
        sa.Column("crm_id", sa.BigInteger, sa.ForeignKey("crm_workspaces.id", ondelete="CASCADE")),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("stage", sa.String(30)),
        sa.Column("owner_rule", sa.String(20), nullable=False, server_default="crm_rule"),
        sa.Column("owner_rules", sa.dialects.postgresql.JSONB, nullable=False, server_default="{}"),
        # Where the route's own round-robin stands (only the worker moves it on).
        sa.Column("rr_cursor", sa.Integer, nullable=False, server_default="-1"),
        sa.Column("source_label", sa.String(120), nullable=False, server_default=""),
        # NULL: use the endpoint's own mapping (source_connections.field_mapping).
        sa.Column("field_mapping", sa.dialects.postgresql.JSONB),
        sa.Column("filter", sa.dialects.postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("repeat_mode", sa.String(20), nullable=False, server_default="new_lead"),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["plugin_connections.tenant_id", "plugin_connections.id"],
            ondelete="CASCADE",
            name="fk_plugin_routes_connection",
        ),
        sa.CheckConstraint("workspace IN ('crm_sales')", name="ck_plugin_routes_workspace"),
        sa.CheckConstraint(
            "owner_rule IN ('crm_rule', 'fixed', 'round_robin', 'by_field')",
            name="ck_plugin_routes_owner_rule",
        ),
        sa.CheckConstraint(
            "repeat_mode IN ('open_lead', 'new_lead')", name="ck_plugin_routes_repeat_mode"
        ),
        sa.CheckConstraint(
            "stage IS NULL OR stage IN ('new', 'contacted', 'qualified')",
            name="ck_plugin_routes_stage",
        ),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_plugin_routes_target ON plugin_routes "
        "(connection_id, workspace, COALESCE(crm_id, 0))"
    )
    op.create_index("ix_plugin_routes_tenant", "plugin_routes", ["tenant_id", "connection_id"])
    _tenant_table("plugin_routes")
    op.execute("GRANT UPDATE (rr_cursor) ON plugin_routes TO janus_worker")

    # Endpoints, numbers and web forms point at their account.
    for table in ("source_connections", "whatsapp_connections"):
        op.add_column(table, sa.Column("plugin_connection_id", sa.BigInteger))
        op.create_foreign_key(
            f"fk_{table}_plugin",
            table,
            "plugin_connections",
            ["tenant_id", "plugin_connection_id"],
            ["tenant_id", "id"],
        )
        op.create_index(f"ix_{table}_plugin", table, ["plugin_connection_id"])
    op.add_column("crm_web_forms", sa.Column("connection_id", sa.BigInteger))
    op.create_foreign_key(
        "fk_crm_web_forms_connection",
        "crm_web_forms",
        "source_connections",
        ["tenant_id", "connection_id"],
        ["tenant_id", "id"],
    )
    # The public submission finds the form's company and its endpoint before RLS knows either.
    op.execute("DROP FUNCTION IF EXISTS public.web_form_by_slug(text)")
    op.execute(
        """
        CREATE FUNCTION public.web_form_by_slug(form_slug text)
        RETURNS TABLE(tenant_id bigint, created_by bigint, active boolean, connection_id bigint)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT f.tenant_id, f.created_by, f.active, f.connection_id FROM public.crm_web_forms f
          WHERE f.slug = form_slug
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.web_form_by_slug(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.web_form_by_slug(text) TO janus_app")

    # The route each event arrived on, taken when it arrived.
    for column in (
        sa.Column("route_id", sa.BigInteger),
        sa.Column("plugin_connection_id", sa.BigInteger),
        sa.Column("crm_id", sa.BigInteger),
        sa.Column("stage", sa.String(30)),
        sa.Column("owner_rule", sa.String(20)),
        sa.Column("owner_rules", sa.dialects.postgresql.JSONB),
        sa.Column("repeat_mode", sa.String(20)),
        sa.Column("source_label", sa.String(120)),
    ):
        op.add_column("raw_events", column)
    # What the lead came in as ("IndiaMART – Delhi branch"), beside its channel.
    op.add_column("leads", sa.Column("source_label", sa.String(120)))
    # A repeat enquiry added to an open lead is written as a note by nobody: it is not a reply,
    # so it must not count as the team's first touch.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.analytics_note_touch() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.author_id IS NULL THEN RETURN NULL; END IF;
          UPDATE public.leads
          SET first_touched_at = NEW.created_at, first_touch_kind = 'follow_up',
              first_touched_by = NEW.author_id
          WHERE tenant_id = NEW.tenant_id AND id = NEW.lead_id AND created_at <= NEW.created_at
            AND (first_touched_at IS NULL OR first_touched_at > NEW.created_at);
          RETURN NULL;
        END $$
        """
    )
    op.execute("GRANT SELECT, INSERT ON lead_notes TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE lead_notes_id_seq TO janus_worker")

    bind = op.get_bind()
    _fold_channel_connections(bind)
    _backfill_web_forms(bind)
    _backfill_sources(bind)


def _fold_channel_connections(bind: sa.engine.Connection) -> None:
    rows = (
        bind.execute(
            sa.text(
                """
            SELECT c.* FROM channel_connections c
            WHERE c.channel = 'whatsapp' AND c.provider = 'meta_cloud'
              AND c.phone_number_id IS NOT NULL AND c.waba_id IS NOT NULL
              AND c.business_token_encrypted IS NOT NULL AND c.app_secret_encrypted IS NOT NULL
              AND NOT EXISTS (
                SELECT 1 FROM whatsapp_connections w WHERE w.phone_number_id = c.phone_number_id
              )
            ORDER BY c.id
            """
            )
        )
        .mappings()
        .all()
    )
    for row in rows:
        source_id = bind.scalar(
            sa.text(
                """
                INSERT INTO source_connections (tenant_id, name, description, kind, preset,
                  field_mapping, public_key, owner_id, status, allowed_origins)
                VALUES (:tenant, 'WhatsApp Business', 'Meta WhatsApp Cloud API', 'oauth',
                  'custom', '[]', :key, :owner, 'available', '{}')
                RETURNING id
                """
            ),
            {"tenant": row["tenant_id"], "key": secrets.token_urlsafe(32), "owner": None},
        )
        has_default = bind.scalar(
            sa.text(
                "SELECT count(*) FROM whatsapp_connections WHERE tenant_id = :t AND is_default"
            ),
            {"t": row["tenant_id"]},
        )
        bind.execute(
            sa.text(
                """
                INSERT INTO whatsapp_connections (tenant_id, connection_id, waba_id,
                  phone_number_id, display_phone, verified_name, access_token_encrypted,
                  app_secret_encrypted, verify_token_hash, provider, channel, label, is_default)
                VALUES (:tenant, :source, :waba, :phone, :display, :name, :token, :secret,
                  :verify, 'meta', 'whatsapp', :label, :default)
                """
            ),
            {
                "tenant": row["tenant_id"],
                "source": source_id,
                "waba": row["waba_id"],
                "phone": row["phone_number_id"],
                "display": row["display_phone"] or "",
                "name": row["verified_name"] or "",
                "token": row["business_token_encrypted"],
                "secret": row["app_secret_encrypted"],
                # Nobody knows this token: the number is set up again (Connect) to verify Meta's
                # callback, which keeps the account and its templates.
                "verify": secrets.token_hex(32),
                "label": (row["name"] or "")[:80],
                "default": not has_default,
            },
        )
    op.execute("ALTER TABLE channel_connections RENAME TO channel_connections_legacy")
    op.execute("REVOKE ALL ON channel_connections_legacy FROM janus_app, janus_worker")
    op.execute("GRANT SELECT ON channel_connections_legacy TO janus_app")


def _backfill_web_forms(bind: sa.engine.Connection) -> None:
    forms = (
        bind.execute(
            sa.text("SELECT id, tenant_id, crm_id, name, created_by FROM crm_web_forms ORDER BY id")
        )
        .mappings()
        .all()
    )
    for form in forms:
        source_id = bind.scalar(
            sa.text(
                """
                INSERT INTO source_connections (tenant_id, crm_id, name, description, kind,
                  preset, field_mapping, public_key, owner_id, status, allowed_origins)
                VALUES (:tenant, :crm, :name, 'Janus web form', 'embed', 'custom',
                  CAST(:mapping AS jsonb), :key, :owner, 'connected', '{}')
                RETURNING id
                """
            ),
            {
                "tenant": form["tenant_id"],
                "crm": form["crm_id"],
                "name": f"Web form: {form['name']}"[:120],
                "mapping": json.dumps(CANONICAL),
                "key": secrets.token_urlsafe(32),
                "owner": form["created_by"],
            },
        )
        bind.execute(
            sa.text("UPDATE crm_web_forms SET connection_id = :s WHERE id = :f"),
            {"s": source_id, "f": form["id"]},
        )


def _backfill_sources(bind: sa.engine.Connection) -> None:
    rows = (
        bind.execute(
            sa.text(
                f"""
            SELECT s.id, s.tenant_id, s.name, s.kind, s.preset, s.status, s.owner_id,
              s.field_mapping, s.last_event_at, s.created_at,
              COALESCE(w.crm_id, s.crm_id) AS crm_id,
              w.id AS number_id, w.label AS number_label, w.display_phone,
              {SOURCE_PLUGIN} AS plugin
            FROM source_connections s
            LEFT JOIN whatsapp_connections w ON w.connection_id = s.id
            WHERE s.kind <> 'manual' AND s.plugin_connection_id IS NULL
            ORDER BY s.id
            """
            )
        )
        .mappings()
        .all()
    )
    for row in rows:
        chat = row["kind"] == "oauth"
        label = (
            (row["number_label"] or row["display_phone"] or row["name"]) if chat else row["name"]
        )
        paused = row["status"] == "available" and not chat
        if row["status"] == "disconnected" or paused:
            status = "disconnected"
        elif chat and row["status"] == "available":
            status = "needs_attention"  # waiting for Meta's (or the inbox's) first check
        else:
            status = "connected"
        crm_id = row["crm_id"] or bind.scalar(
            sa.text(
                "SELECT id FROM crm_workspaces WHERE tenant_id = :t AND is_default "
                "ORDER BY id LIMIT 1"
            ),
            {"t": row["tenant_id"]},
        )
        plugin_id = bind.scalar(
            sa.text(
                """
                INSERT INTO plugin_connections (tenant_id, plugin, label, status, config,
                  last_event_at, created_by, created_at)
                VALUES (:tenant, :plugin, :label, :status, CAST(:config AS jsonb), :last, :owner,
                  :created)
                RETURNING id
                """
            ),
            {
                "tenant": row["tenant_id"],
                "plugin": row["plugin"],
                "label": (label or "Connection")[:120],
                "status": status,
                # These were shown a callback URL carrying ?token=; it keeps working for them.
                "config": json.dumps(
                    {"query_token": True}
                    if row["kind"] == "webhook"
                    and row["preset"] not in ("custom", "google_ads_lead_form")
                    else {}
                ),
                "last": row["last_event_at"],
                "owner": row["owner_id"],
                "created": row["created_at"],
            },
        )
        # Google Ads forms send the same person again and again: their repeat enquiries join the
        # open lead. Everything else keeps today's behaviour (a new lead each time).
        repeat = "open_lead" if row["plugin"] == "google_ads" else "new_lead"
        bind.execute(
            sa.text(
                """
                INSERT INTO plugin_routes (tenant_id, connection_id, workspace, crm_id, enabled,
                  owner_rule, owner_rules, field_mapping, repeat_mode, created_by)
                VALUES (:tenant, :plugin, 'crm_sales', :crm, :enabled, 'crm_rule',
                  CAST(:rules AS jsonb), CAST(:mapping AS jsonb), :repeat, :owner)
                """
            ),
            {
                "tenant": row["tenant_id"],
                "plugin": plugin_id,
                "crm": crm_id,
                "enabled": True,
                "rules": json.dumps({"userId": row["owner_id"]} if row["owner_id"] else {}),
                # A CSV source's mapping follows each file's columns, so it stays on the source.
                "mapping": None
                if chat or row["kind"] == "csv"
                else json.dumps(row["field_mapping"]),
                "repeat": repeat,
                "owner": row["owner_id"],
            },
        )
        bind.execute(
            sa.text("UPDATE source_connections SET plugin_connection_id = :p WHERE id = :s"),
            {"p": plugin_id, "s": row["id"]},
        )
        if row["number_id"]:
            bind.execute(
                sa.text(
                    "UPDATE whatsapp_connections SET plugin_connection_id = :p, "
                    "crm_id = COALESCE(crm_id, :crm) WHERE id = :w"
                ),
                {"p": plugin_id, "w": row["number_id"], "crm": crm_id},
            )
    # Every event is counted against its source's one route; events not yet processed also take
    # the route's settings now, as if they had been taken on arrival.
    bind.execute(
        sa.text(
            """
        UPDATE raw_events e
        SET route_id = r.id, plugin_connection_id = r.connection_id
        FROM ingest_receipts i
        JOIN source_connections s ON s.id = i.connection_id
        JOIN plugin_routes r ON r.connection_id = s.plugin_connection_id
        WHERE e.receipt_id = i.id AND e.received_day = i.received_day AND e.route_id IS NULL
        """
        )
    )
    bind.execute(
        sa.text(
            """
        UPDATE raw_events e
        SET crm_id = r.crm_id, stage = r.stage, owner_rule = r.owner_rule,
            owner_rules = r.owner_rules, repeat_mode = r.repeat_mode,
            source_label = r.source_label
        FROM plugin_routes r
        WHERE r.id = e.route_id AND e.status <> 'processed'
        """
        )
    )


def downgrade() -> None:
    op.execute("REVOKE SELECT, INSERT ON lead_notes FROM janus_worker")
    op.execute("ALTER TABLE channel_connections_legacy RENAME TO channel_connections")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON channel_connections TO janus_app")
    op.drop_column("leads", "source_label")
    for column in (
        "route_id",
        "plugin_connection_id",
        "crm_id",
        "stage",
        "owner_rule",
        "owner_rules",
        "repeat_mode",
        "source_label",
    ):
        op.drop_column("raw_events", column)
    op.execute("DROP FUNCTION IF EXISTS public.web_form_by_slug(text)")
    op.execute(
        """
        CREATE FUNCTION public.web_form_by_slug(form_slug text)
        RETURNS TABLE(tenant_id bigint, created_by bigint, active boolean)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
          SELECT f.tenant_id, f.created_by, f.active FROM public.crm_web_forms f
          WHERE f.slug = form_slug
        $$
        """
    )
    op.execute("GRANT EXECUTE ON FUNCTION public.web_form_by_slug(text) TO janus_app")
    op.drop_constraint("fk_crm_web_forms_connection", "crm_web_forms")
    op.drop_column("crm_web_forms", "connection_id")
    for table in ("source_connections", "whatsapp_connections"):
        op.drop_constraint(f"fk_{table}_plugin", table)
        op.drop_column(table, "plugin_connection_id")
    op.drop_table("plugin_routes")
    op.drop_table("plugin_connections")
