"""Row-level security and app grants for the tenant tables added after the RLS-first modules.

The enterprise CRM, AI, inbox and team-chat tables were created without a tenant policy, so
company isolation for them rested only on application WHERE clauses. This gives every one of them
the same `tenant_id = app_tenant()` policy the leads and contacts use, forces RLS on two tables
that had it enabled but not forced, grants janus_app explicitly (instead of relying on default
privileges, which a database not built by docker/init-db.sh does not have), and grants
janus_worker what the workflow runner writes.

Two code paths look up a row before they know the company, which RLS would hide; each gets a
narrow SECURITY DEFINER function: public web-form submission (form by slug) and the scheduled
team-message sender (which companies have messages due).

Revision ID: 0121
Revises: 0120
"""

from alembic import op

revision: str = "0121"
down_revision: str = "0120"
branch_labels = None
depends_on = None

# Every table here has a NOT NULL-in-practice tenant_id and is only ever read inside one company.
TENANT_TABLES = (
    "ai_agent_runs",
    "ai_agents",
    "ai_conversations",
    "ai_memory",
    "ai_messages",
    "channel_votes",
    "contact_entries",
    "conversation_notes",
    "conversation_tag_links",
    "conversation_tags",
    "crm_activities",
    "crm_attachments",
    "crm_contact_tags",
    "crm_custom_field_defs",
    "crm_custom_field_vals",
    "crm_deal_items",
    "crm_duplicate_groups",
    "crm_email_sequences",
    "crm_email_templates",
    "crm_lead_scores",
    "crm_lead_tags",
    "crm_members",
    "crm_products",
    "crm_quote_versions",
    "crm_quotes",
    "crm_sales_targets",
    "crm_sequence_enrollments",
    "crm_sequence_step_executions",
    "crm_tags",
    "crm_web_forms",
    "crm_workspaces",
    "knowledge_chunks",
    "knowledge_collections",
    "knowledge_sources",
    "message_templates",
    "quick_replies",
    "team_call_events",
    "team_message_seen",
    "team_presence",
    "team_saved_messages",
    "team_scheduled_messages",
    "team_space_favourites",
    "team_space_mutes",
    "template_versions",
)

# Quote lines carry no tenant_id; they belong to whichever company can see their quote.
QUOTE_ITEMS = "crm_quote_items"

# Had RLS enabled but not forced, so a connection as the table owner skipped the policy.
NOT_FORCED = ("business_settings", "portfolio_logos")

# What the workflow runner (business/engine.py, run by the worker) reads and writes.
WORKER_TABLES = ("crm_activities", "crm_tags", "crm_lead_tags")


def _sequences(table: str, verb: str, role: str) -> None:
    """Grant or revoke the table's own id sequences (serial columns need USAGE to insert)."""
    action = f"GRANT USAGE, SELECT ON SEQUENCE %I TO {role}"
    if verb == "revoke":
        action = f"REVOKE USAGE, SELECT ON SEQUENCE %I FROM {role}"
    op.execute(
        f"""DO $$ DECLARE s text; BEGIN
          FOR s IN SELECT seq.relname FROM pg_class seq
            JOIN pg_depend d ON d.objid = seq.oid AND d.deptype IN ('a', 'i')
            JOIN pg_class t ON t.oid = d.refobjid
            WHERE seq.relkind = 'S' AND t.relname = '{table}'
          LOOP EXECUTE format('{action}', s); END LOOP;
        END $$"""
    )


def upgrade() -> None:
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_access ON {table}")
        op.execute(
            f"CREATE POLICY tenant_access ON {table} USING (tenant_id = app_tenant()) "
            "WITH CHECK (tenant_id = app_tenant())"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO janus_app")
        _sequences(table, "grant", "janus_app")

    op.execute(f"ALTER TABLE {QUOTE_ITEMS} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {QUOTE_ITEMS} FORCE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS quote_access ON {QUOTE_ITEMS}")
    # crm_quotes is itself tenant-scoped, so the subquery only ever sees this company's quotes.
    op.execute(
        f"CREATE POLICY quote_access ON {QUOTE_ITEMS} "
        "USING (EXISTS (SELECT 1 FROM crm_quotes q WHERE q.id = quote_id)) "
        "WITH CHECK (EXISTS (SELECT 1 FROM crm_quotes q WHERE q.id = quote_id))"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {QUOTE_ITEMS} TO janus_app")
    _sequences(QUOTE_ITEMS, "grant", "janus_app")

    for table in NOT_FORCED:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    for table in WORKER_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO janus_worker")
        _sequences(table, "grant", "janus_worker")

    op.execute("""CREATE FUNCTION public.web_form_by_slug(form_slug text)
      RETURNS TABLE(tenant_id bigint, created_by bigint, active boolean)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT f.tenant_id, f.created_by, f.active FROM public.crm_web_forms f
      WHERE f.slug = form_slug
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.web_form_by_slug(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.web_form_by_slug(text) TO janus_app")

    op.execute("""CREATE FUNCTION public.tenants_with_due_scheduled_messages()
      RETURNS SETOF bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT m.tenant_id FROM public.team_scheduled_messages m
      WHERE NOT m.sent AND m.send_at <= now()
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.tenants_with_due_scheduled_messages() FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.tenants_with_due_scheduled_messages() TO janus_app"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.tenants_with_due_scheduled_messages()")
    op.execute("DROP FUNCTION IF EXISTS public.web_form_by_slug(text)")

    for table in WORKER_TABLES:
        _sequences(table, "revoke", "janus_worker")
        op.execute(f"REVOKE SELECT, INSERT, UPDATE ON {table} FROM janus_worker")

    for table in NOT_FORCED:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")

    _sequences(QUOTE_ITEMS, "revoke", "janus_app")
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON {QUOTE_ITEMS} FROM janus_app")
    op.execute(f"DROP POLICY IF EXISTS quote_access ON {QUOTE_ITEMS}")
    op.execute(f"ALTER TABLE {QUOTE_ITEMS} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {QUOTE_ITEMS} DISABLE ROW LEVEL SECURITY")

    for table in TENANT_TABLES:
        _sequences(table, "revoke", "janus_app")
        op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON {table} FROM janus_app")
        op.execute(f"DROP POLICY IF EXISTS tenant_access ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
