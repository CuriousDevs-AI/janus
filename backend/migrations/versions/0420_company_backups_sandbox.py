"""Company backups (encrypted, on demand and scheduled), restore, and a linked sandbox company.

company_backup_settings  one row per company: the schedule (off, daily, weekly), how many
                         scheduled backups to keep, and the company's own backup key, stored
                         encrypted with the server's key (never shown, never in an archive).
company_backups          one backup: who asked (or the schedule), where it stands, its size, how
                         many rows and files, a summary of what is in it (the manifest, no data),
                         and where the encrypted archive is in the file store.
company_data_jobs        work the worker does across companies: restore a backup into a new
                         company or over this one, and copy, reset or clear a sandbox. Readable
                         from the company that asked and the company it writes into.
company_sandboxes        a sandbox company linked to the company it was copied from. Nothing is
                         ever sent to customers from a sandbox (checked at every send).
company_backup_worker_grants  what this migration granted the worker, so downgrade revokes only
                         that (the worker reads and writes every table a backup covers).

claim_company_backup() and claim_company_data_job() hand the worker its next job;
queue_due_company_backups() starts the scheduled ones that are due.

Revision ID: 0420
Revises: 0340
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0420"
down_revision: str = "0340"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Every table a backup covers (janus_api/backup/plan.py): the worker reads them to back up and
# writes them to restore. Tables that do not exist on a database are skipped.
RESTORE_TABLES = (
    "ai_agents",
    "automation_folders",
    "automation_workflow_versions",
    "automation_workflows",
    "booking_pages",
    "bookings",
    "business_report_schedules",
    "business_saved_reports",
    "business_settings",
    "business_workspaces",
    "chat_media",
    "company_document_files",
    "company_documents",
    "company_locations",
    "company_notification_defaults",
    "company_registrations",
    "company_rules",
    "compliance_filings",
    "compliance_profiles",
    "contact_entries",
    "contacts",
    "conversation_members",
    "conversation_tag_links",
    "conversation_tags",
    "crm_accounts",
    "crm_activities",
    "crm_attachments",
    "crm_contact_tags",
    "crm_custom_field_defs",
    "crm_custom_field_vals",
    "crm_deal_history",
    "crm_deal_items",
    "crm_deal_splits",
    "crm_lead_scores",
    "crm_lead_tags",
    "crm_members",
    "crm_products",
    "crm_quote_events",
    "crm_quote_items",
    "crm_quote_series",
    "crm_quote_settings",
    "crm_quote_versions",
    "crm_quotes",
    "crm_sales_targets",
    "crm_scoring_learned",
    "crm_scoring_versions",
    "crm_sequence_enrollments",
    "crm_sequence_step_executions",
    "crm_sequence_steps",
    "crm_sequences",
    "crm_tags",
    "crm_web_forms",
    "crm_workspaces",
    "csv_imports",
    "customer_call_signals",
    "customer_calls",
    "customer_notes",
    "data_import_templates",
    "deals",
    "finance_bank_lines",
    "finance_bank_movements",
    "finance_bill_payments",
    "finance_bills",
    "finance_budget_lines",
    "finance_budget_movements",
    "finance_budget_plans",
    "finance_close_reviews",
    "finance_credit_notes",
    "finance_expenses",
    "finance_fund_requests",
    "finance_history_customers",
    "finance_history_months",
    "finance_invoice_lines",
    "finance_invoices",
    "finance_payments",
    "finance_payroll_postings",
    "finance_petty_cash_top_ups",
    "finance_settings",
    "goals",
    "hr_payslips",
    "hr_records",
    "ingest_receipts",
    "it_changes",
    "knowledge_chunks",
    "knowledge_collections",
    "knowledge_files",
    "knowledge_sources",
    "lead_notes",
    "leads",
    "message_templates",
    "ops_adjustments",
    "ops_batches",
    "ops_count_lines",
    "ops_counts",
    "ops_dispatch_lines",
    "ops_dispatches",
    "ops_items",
    "ops_movements",
    "ops_po_lines",
    "ops_purchase_orders",
    "ops_requisitions",
    "ops_returns",
    "ops_transfers",
    "portfolio_customer_merges",
    "portfolio_knowledge",
    "portfolio_logos",
    "portfolio_targets",
    "project_allocations",
    "project_change_requests",
    "project_milestones",
    "project_tasks",
    "project_timeline_entries",
    "project_timeline_members",
    "project_timelines",
    "project_timesheets",
    "projects",
    "quick_replies",
    "source_connections",
    "support_tickets",
    "suppression_list",
    "template_parameters",
    "template_status_history",
    "template_versions",
    "whatsapp_conversations",
    "whatsapp_messages",
    "workspace_state",
)
# Read for the archive's reference data (who was a member, custom roles), never wiped.
REFERENCE = {
    "roles": ("SELECT", "INSERT"),
    "memberships": ("SELECT",),
    "tenants": ("SELECT",),
    "users": ("SELECT",),
    # Written by triggers on restored rows (chat history and lead stage reports).
    "chat_events": ("INSERT",),
    "chat_waits": ("SELECT", "INSERT", "UPDATE"),
    "crm_lead_stage_history": ("INSERT",),
}
NEW_TABLES = (
    "company_backup_settings",
    "company_backups",
    "company_data_jobs",
    "company_sandboxes",
)


def _grant_missing(table: str, privilege: str) -> None:
    """Grants the worker a privilege on a table it does not already have, and notes it."""
    op.execute(
        f"""DO $$ BEGIN
          IF to_regclass('public.{table}') IS NOT NULL
             AND NOT has_table_privilege('janus_worker', 'public.{table}', '{privilege}') THEN
            EXECUTE 'GRANT {privilege} ON public.{table} TO janus_worker';
            INSERT INTO company_backup_worker_grants(object, privilege, kind)
              VALUES ('{table}', '{privilege}', 'table');
          END IF;
        END $$"""
    )


def _sequence_grants(table: str) -> None:
    """Restoring a table whose id comes from a plain sequence (not an identity) needs USAGE."""
    op.execute(
        f"""DO $$ DECLARE seq text; BEGIN
          IF to_regclass('public.{table}') IS NULL OR NOT EXISTS (
              SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('public.{table}')
                 AND attname = 'id' AND NOT attisdropped) THEN
            RETURN;
          END IF;
          seq := pg_get_serial_sequence('public.{table}', 'id');
          IF seq IS NOT NULL AND NOT has_sequence_privilege('janus_worker', seq, 'USAGE') THEN
            EXECUTE format('GRANT USAGE ON SEQUENCE %s TO janus_worker', seq);
            INSERT INTO company_backup_worker_grants(object, privilege, kind)
              VALUES (seq, 'USAGE', 'sequence');
          END IF;
        END $$"""
    )


def _tenant_table(name: str, *columns: sa.Column, **kw: object) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        *columns,
        **kw,
    )


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True))


def upgrade() -> None:
    _tenant_table(
        "company_backup_settings",
        sa.Column("frequency", sa.String(10), nullable=False, server_default="off"),
        sa.Column("keep", sa.SmallInteger, nullable=False, server_default="7"),
        # The company's own archive key (32 random bytes), encrypted with the server's key.
        sa.Column("wrapped_key", sa.Text, nullable=False),
        _stamp("next_run_at"),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("tenant_id", name="uq_company_backup_settings_tenant"),
        sa.CheckConstraint(
            "frequency IN ('off', 'daily', 'weekly')", name="ck_company_backup_frequency"
        ),
        sa.CheckConstraint("keep BETWEEN 1 AND 30", name="ck_company_backup_keep"),
    )
    _tenant_table(
        "company_backups",
        sa.Column("kind", sa.String(10), nullable=False, server_default="manual"),
        sa.Column("status", sa.String(10), nullable=False, server_default="queued"),
        sa.Column("requested_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("file_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("storage_key", sa.String(255)),
        sa.Column("file_bytes", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("rows_done", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("files_done", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tables_done", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tables_total", sa.Integer, nullable=False, server_default="0"),
        sa.Column("format_version", sa.SmallInteger, nullable=False, server_default="1"),
        # What is in it (tables and row counts, what was left out): never any record data.
        sa.Column("manifest", JSONB, nullable=False, server_default="{}"),
        sa.Column("downloads", sa.Integer, nullable=False, server_default="0"),
        # A one-time download pass after the Owner re-enters their password (and 2-step code).
        sa.Column("ticket_hash", sa.String(64)),
        _stamp("ticket_expires_at"),
        sa.Column("error", sa.String(500)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        _stamp("started_at"),
        _stamp("finished_at"),
        _stamp("claimed_at"),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.CheckConstraint("kind IN ('manual', 'scheduled')", name="ck_company_backups_kind"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'ready', 'failed', 'deleted')",
            name="ck_company_backups_status",
        ),
    )
    op.create_index("ix_company_backups_tenant", "company_backups", ["tenant_id", "id"])
    op.create_index(
        "uq_company_backups_one_active",
        "company_backups",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    _tenant_table(
        "company_data_jobs",
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column(
            "target_tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "backup_id", sa.BigInteger, sa.ForeignKey("company_backups.id", ondelete="SET NULL")
        ),
        sa.Column("sample", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("status", sa.String(10), nullable=False, server_default="queued"),
        sa.Column("requested_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("rows_done", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("tables_done", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tables_total", sa.Integer, nullable=False, server_default="0"),
        sa.Column("result", JSONB, nullable=False, server_default="{}"),
        sa.Column("error", sa.String(500)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        _stamp("started_at"),
        _stamp("finished_at"),
        _stamp("claimed_at"),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.CheckConstraint(
            "kind IN ('restore_new', 'restore_replace', 'sandbox_copy', 'sandbox_reset',"
            " 'sandbox_delete')",
            name="ck_company_data_jobs_kind",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')", name="ck_company_data_jobs_status"
        ),
    )
    op.create_index("ix_company_data_jobs_tenant", "company_data_jobs", ["tenant_id", "id"])
    op.create_index("ix_company_data_jobs_target", "company_data_jobs", ["target_tenant_id", "id"])
    op.create_index(
        "uq_company_data_jobs_one_active",
        "company_data_jobs",
        ["target_tenant_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    _tenant_table(
        "company_sandboxes",
        sa.Column(
            "source_tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("copy_mode", sa.String(10), nullable=False, server_default="sample"),
        sa.Column("status", sa.String(10), nullable=False, server_default="active"),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        _stamp("reset_at"),
        _stamp("deleted_at"),
        sa.UniqueConstraint("tenant_id", name="uq_company_sandboxes_tenant"),
        sa.CheckConstraint("copy_mode IN ('sample', 'all')", name="ck_company_sandboxes_mode"),
        sa.CheckConstraint("status IN ('active', 'deleted')", name="ck_company_sandboxes_status"),
    )
    op.create_index(
        "uq_company_sandboxes_one_per_source",
        "company_sandboxes",
        ["source_tenant_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    for table in NEW_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for table in ("company_backup_settings", "company_backups"):
        op.execute(
            f"CREATE POLICY tenant_only ON {table} USING (tenant_id = app_tenant()) "
            "WITH CHECK (tenant_id = app_tenant())"
        )
    # A restore or sandbox job is seen from the company that asked and the one it writes into.
    op.execute(
        "CREATE POLICY both_companies ON company_data_jobs "
        "USING (tenant_id = app_tenant() OR target_tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant() OR target_tenant_id = app_tenant())"
    )
    op.execute(
        "CREATE POLICY both_companies ON company_sandboxes "
        "USING (tenant_id = app_tenant() OR source_tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant() OR source_tenant_id = app_tenant())"
    )
    for table in NEW_TABLES:
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO janus_app")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO janus_app")
    op.execute("GRANT SELECT, UPDATE ON company_backups TO janus_worker")
    op.execute("GRANT SELECT ON company_backup_settings TO janus_worker")
    op.execute("GRANT SELECT, UPDATE ON company_data_jobs TO janus_worker")
    op.execute("GRANT SELECT ON company_sandboxes TO janus_worker")

    op.create_table(
        "company_backup_worker_grants",
        sa.Column("object", sa.Text, nullable=False),
        sa.Column("privilege", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("object", "privilege", name="pk_company_backup_worker_grants"),
    )
    for table in RESTORE_TABLES:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            _grant_missing(table, privilege)
        _sequence_grants(table)
    for table, privileges in REFERENCE.items():
        for privilege in privileges:
            _grant_missing(table, privilege)
    # Replacing a company's records first clears rows elsewhere that point at them (a log entry
    # about a lead, a connection's default CRM): the worker may read, update and delete those.
    listed = ", ".join(f"'{table}'" for table in RESTORE_TABLES)
    op.execute(
        f"""DO $$ DECLARE dep record; priv text; BEGIN
          FOR dep IN
            SELECT DISTINCT c.conrelid::regclass::text AS name FROM pg_constraint c
             WHERE c.contype = 'f' AND c.confrelid::regclass::text IN ({listed})
               AND c.conrelid::regclass::text NOT IN ({listed})
               AND c.conrelid::regclass::text NOT LIKE 'company_%'
          LOOP
            FOREACH priv IN ARRAY ARRAY['SELECT', 'UPDATE', 'DELETE'] LOOP
              IF NOT has_table_privilege('janus_worker', dep.name, priv) THEN
                EXECUTE format('GRANT %s ON %s TO janus_worker', priv, dep.name);
                INSERT INTO company_backup_worker_grants(object, privilege, kind)
                  VALUES (dep.name, priv, 'table');
              END IF;
            END LOOP;
          END LOOP;
        END $$"""
    )

    # The next backup to build: a queued one, or a running one whose worker went quiet for 15
    # minutes. The worker gives up after three tries.
    op.execute(
        """CREATE FUNCTION public.claim_company_backup()
      RETURNS TABLE(id bigint, tenant_id bigint, attempts smallint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.company_backups b
         SET status = 'running', attempts = b.attempts + 1, claimed_at = now(),
             started_at = coalesce(b.started_at, now())
       WHERE b.id = (
         SELECT x.id FROM public.company_backups x
          WHERE x.status = 'queued'
             OR (x.status = 'running' AND x.claimed_at < now() - interval '15 minutes')
          ORDER BY x.id LIMIT 1 FOR UPDATE SKIP LOCKED)
      RETURNING b.id, b.tenant_id, b.attempts
    $$"""
    )
    op.execute(
        """CREATE FUNCTION public.claim_company_data_job()
      RETURNS TABLE(id bigint, tenant_id bigint, target_tenant_id bigint, attempts smallint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.company_data_jobs j
         SET status = 'running', attempts = j.attempts + 1, claimed_at = now(),
             started_at = coalesce(j.started_at, now())
       WHERE j.id = (
         SELECT x.id FROM public.company_data_jobs x
          WHERE x.status = 'queued'
             OR (x.status = 'running' AND x.claimed_at < now() - interval '15 minutes')
          ORDER BY x.id LIMIT 1 FOR UPDATE SKIP LOCKED)
      RETURNING j.id, j.tenant_id, j.target_tenant_id, j.attempts
    $$"""
    )
    # Scheduled backups that are due: queued for the Owner who set the schedule (the worker checks
    # they are still Owner), unless one is already being made; the next run moves on either way.
    op.execute(
        """CREATE FUNCTION public.queue_due_company_backups()
      RETURNS integer
      LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      DECLARE due record; queued integer := 0;
      BEGIN
        FOR due IN
          SELECT s.id, s.tenant_id, s.updated_by, s.frequency FROM public.company_backup_settings s
           WHERE s.frequency <> 'off' AND s.next_run_at IS NOT NULL AND s.next_run_at <= now()
           ORDER BY s.next_run_at LIMIT 20 FOR UPDATE SKIP LOCKED
        LOOP
          UPDATE public.company_backup_settings
             SET next_run_at = now() + CASE WHEN due.frequency = 'daily'
                                            THEN interval '1 day' ELSE interval '7 days' END
           WHERE id = due.id;
          IF NOT EXISTS (SELECT 1 FROM public.company_backups b
                          WHERE b.tenant_id = due.tenant_id AND b.status IN ('queued', 'running'))
          THEN
            INSERT INTO public.company_backups(tenant_id, kind, status, requested_by)
              VALUES (due.tenant_id, 'scheduled', 'queued', due.updated_by);
            queued := queued + 1;
          END IF;
        END LOOP;
        RETURN queued;
      END
    $$"""
    )
    for name in ("claim_company_backup", "claim_company_data_job", "queue_due_company_backups"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{name}() TO janus_worker")


def downgrade() -> None:
    for name in ("queue_due_company_backups", "claim_company_data_job", "claim_company_backup"):
        op.execute(f"DROP FUNCTION IF EXISTS public.{name}()")
    op.execute(
        """DO $$ DECLARE g record; BEGIN
          FOR g IN SELECT object, privilege, kind FROM company_backup_worker_grants LOOP
            IF g.kind = 'sequence' THEN
              EXECUTE format('REVOKE USAGE ON SEQUENCE %s FROM janus_worker', g.object);
            ELSIF to_regclass('public.' || g.object) IS NOT NULL THEN
              EXECUTE format('REVOKE %s ON public.%I FROM janus_worker', g.privilege, g.object);
            END IF;
          END LOOP;
        END $$"""
    )
    op.drop_table("company_backup_worker_grants")
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
