"""Bring your data: the guided importer and CRM migrations (Zoho CRM, HubSpot, LeadSquared).

data_imports         one import: a file (CSV / Excel) or a pull from another CRM's API; its parts
                     (one per object: leads, customers, companies, deals, activities), the column
                     mapping, owner and stage maps, the dry-run preview, progress and counts.
data_import_issues   rows that failed, were skipped or came in with a warning (the error report).
data_import_links    every record an import created or filled in, with the old system's id: the
                     undo list, and how deals and notes find the customer they belong to.
data_import_templates  a company's saved column mapping per old system and object.
import_oauth_states  the one-time state of a "Sign in with Zoho / HubSpot" round trip (CSRF).

The worker does the heavy part (reading big files, fetching from the API, writing rows, undoing)
in its own "imports" lane; claim_data_import() hands it the next import that has work due. Undo
needs the worker to delete what an import created, so it gets DELETE on those tables (row-level
security still keeps it to one company at a time).

Revision ID: 0230
Revises: 0220
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0230"
down_revision: str = "0220"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "data_imports",
    "data_import_issues",
    "data_import_links",
    "data_import_templates",
    "import_oauth_states",
)
# What the worker writes while importing, and deletes when an import is undone.
WORKER_WRITES = (
    "contacts",
    "crm_accounts",
    "leads",
    "deals",
    "crm_activities",
    "lead_notes",
    "customer_notes",
    "ingest_receipts",
)
# Earlier migrations already let the worker read and add (and mostly change) these rows, read
# plugin_connections and crm_workspaces, and refresh a plugin's sign-in and health columns
# (0190, 0210, 0220). This migration grants, and on downgrade revokes, only what it adds, so a
# downgrade never takes away what the ingest worker and the earlier pollers rely on.
WORKER_ADDS = {
    **{table: "DELETE" for table in WORKER_WRITES},
    "customer_notes": "INSERT, UPDATE, DELETE",
    "lead_notes": "UPDATE, DELETE",
    "ingest_receipts": "UPDATE, DELETE",
}

STATUSES = (
    "'analysing', 'fetching', 'mapping', 'previewing', 'ready', 'importing', 'completed', "
    "'completed_with_errors', 'failed', 'undoing', 'undone', 'cancelled'"
)


def _tenant_table(name: str) -> None:
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_only ON {name} USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO janus_app")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {name}_id_seq TO janus_app")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO janus_worker")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {name}_id_seq TO janus_worker")


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True)


def _tenant() -> sa.Column:
    return sa.Column(
        "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "data_imports",
        _id(),
        _tenant(),
        # generic | zoho_crm | hubspot | leadsquared | salesforce | ... | tally_ledgers
        sa.Column("system", sa.String(30), nullable=False),
        sa.Column("origin", sa.String(10), nullable=False, server_default="file"),
        sa.Column(
            "connection_id",
            sa.BigInteger,
            sa.ForeignKey("plugin_connections.id", ondelete="SET NULL"),
        ),
        sa.Column("crm_id", sa.BigInteger, sa.ForeignKey("crm_workspaces.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(24), nullable=False, server_default="analysing"),
        sa.Column("file_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("file_bytes", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("parts", JSONB, nullable=False, server_default="[]"),
        sa.Column("options", JSONB, nullable=False, server_default="{}"),
        sa.Column("preview", JSONB, nullable=False, server_default="{}"),
        sa.Column("counts", JSONB, nullable=False, server_default="{}"),
        # Where the worker stands: {"part": 0, "chunk": 3} while importing, provider state while
        # fetching. Never secrets.
        sa.Column("cursor", JSONB, nullable=False, server_default="{}"),
        sa.Column("rows_total", sa.Integer, nullable=False, server_default="0"),
        sa.Column("rows_done", sa.Integer, nullable=False, server_default="0"),
        sa.Column("error", sa.String(500)),
        # The manual-entry endpoint whose receipts the imported leads carry.
        sa.Column("receipt_connection_id", sa.BigInteger),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        _now("created_at"),
        _now("updated_at"),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("undo_until", sa.DateTime(timezone=True)),
        sa.Column("undone_at", sa.DateTime(timezone=True)),
        sa.Column("undone_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        _now("available_at"),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_data_imports_tenant_id"),
        sa.CheckConstraint(f"status IN ({STATUSES})", name="ck_data_imports_status"),
        sa.CheckConstraint("origin IN ('file', 'api')", name="ck_data_imports_origin"),
        sa.CheckConstraint("system ~ '^[a-z0-9_]{2,30}$'", name="ck_data_imports_system"),
    )
    op.create_index("ix_data_imports_tenant", "data_imports", ["tenant_id", "id"])
    op.create_index(
        "ix_data_imports_due",
        "data_imports",
        ["available_at", "id"],
        postgresql_where=sa.text(
            "status IN ('analysing', 'fetching', 'previewing', 'importing', 'undoing')"
        ),
    )
    _tenant_table("data_imports")

    op.create_table(
        "data_import_issues",
        _id(),
        _tenant(),
        sa.Column("import_id", sa.BigInteger, nullable=False),
        sa.Column("phase", sa.String(10), nullable=False),
        sa.Column("part", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("row_number", sa.Integer, nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("message", sa.String(300), nullable=False),
        sa.Column("row", JSONB, nullable=False, server_default="[]"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id"],
            ["data_imports.tenant_id", "data_imports.id"],
            ondelete="CASCADE",
            name="fk_data_import_issues_import",
        ),
        sa.CheckConstraint("phase IN ('preview', 'import')", name="ck_data_import_issues_phase"),
        sa.CheckConstraint(
            "severity IN ('error', 'warning', 'skipped')", name="ck_data_import_issues_severity"
        ),
    )
    op.create_index(
        "ix_data_import_issues_import", "data_import_issues", ["import_id", "phase", "id"]
    )
    _tenant_table("data_import_issues")

    op.create_table(
        "data_import_links",
        _id(),
        _tenant(),
        sa.Column("import_id", sa.BigInteger, nullable=False),
        sa.Column("system", sa.String(30), nullable=False),
        # leads | customers | companies | deals | activities
        sa.Column("object", sa.String(20), nullable=False),
        sa.Column("external_id", sa.String(120)),
        # contacts | crm_accounts | leads | deals | crm_activities | lead_notes | customer_notes |
        # ingest_receipts
        sa.Column("record_table", sa.String(30), nullable=False),
        sa.Column("record_id", sa.BigInteger, nullable=False),
        # True: the import made it (undo deletes it). False: an existing record it filled in.
        sa.Column("created", sa.Boolean, nullable=False, server_default="true"),
        # For a filled-in record: {"field": [old, new]}, put back on undo if still `new`.
        sa.Column("filled", JSONB),
        _now("created_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "import_id"],
            ["data_imports.tenant_id", "data_imports.id"],
            ondelete="CASCADE",
            name="fk_data_import_links_import",
        ),
    )
    op.create_index(
        "ix_data_import_links_import", "data_import_links", ["import_id", "record_table", "id"]
    )
    op.create_index(
        "ix_data_import_links_external",
        "data_import_links",
        ["tenant_id", "system", "external_id"],
        postgresql_where=sa.text("external_id IS NOT NULL"),
    )
    _tenant_table("data_import_links")

    op.create_table(
        "data_import_templates",
        _id(),
        _tenant(),
        sa.Column("system", sa.String(30), nullable=False),
        sa.Column("object", sa.String(20), nullable=False),
        sa.Column("mapping", JSONB, nullable=False, server_default="{}"),
        sa.Column("stage_map", JSONB, nullable=False, server_default="{}"),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        _now("updated_at"),
        sa.UniqueConstraint("tenant_id", "system", "object", name="uq_data_import_templates"),
    )
    _tenant_table("data_import_templates")

    op.create_table(
        "import_oauth_states",
        _id(),
        _tenant(),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("state_hash", sa.String(64), nullable=False, unique=True),
        # {"label": "...", "dc": "in"}: never secrets.
        sa.Column("data", JSONB, nullable=False, server_default="{}"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    _tenant_table("import_oauth_states")

    # Imported calls, meetings and tasks say where they came from.
    op.drop_constraint("ck_crm_activities_source", "crm_activities")
    op.create_check_constraint(
        "ck_crm_activities_source",
        "crm_activities",
        "source IN ('manual', 'follow_up', 'sequence', 'automation', 'ai', 'import')",
    )

    for table, privileges in WORKER_ADDS.items():
        op.execute(f"GRANT {privileges} ON {table} TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE customer_notes_id_seq TO janus_worker")

    op.execute(
        """CREATE FUNCTION public.claim_data_import()
      RETURNS TABLE(id bigint, tenant_id bigint, attempts smallint)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.data_imports d
         SET attempts = d.attempts + 1, claimed_at = now()
       WHERE d.id = (
         SELECT i.id FROM public.data_imports i
          WHERE i.status IN ('analysing', 'fetching', 'previewing', 'importing', 'undoing')
            AND i.available_at <= now()
            AND (i.claimed_at IS NULL OR i.claimed_at < now() - interval '10 minutes')
          ORDER BY i.available_at, i.id LIMIT 1 FOR UPDATE SKIP LOCKED)
      RETURNING d.id, d.tenant_id, d.attempts
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_data_import() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_data_import() TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.claim_data_import()")
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE customer_notes_id_seq FROM janus_worker")
    for table, privileges in WORKER_ADDS.items():
        op.execute(f"REVOKE {privileges} ON {table} FROM janus_worker")
    op.execute("UPDATE crm_activities SET source = 'manual' WHERE source = 'import'")
    op.drop_constraint("ck_crm_activities_source", "crm_activities")
    op.create_check_constraint(
        "ck_crm_activities_source",
        "crm_activities",
        "source IN ('manual', 'follow_up', 'sequence', 'automation', 'ai')",
    )
    for table in reversed(TABLES):
        op.drop_table(table)
