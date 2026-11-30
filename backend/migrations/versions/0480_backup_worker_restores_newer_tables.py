"""Company restores cover the tables added since backups were built.

A restore runs as the worker and puts back only the tables it may read, write and clear; the rest
were skipped without a word. These came after 0420 (or were missed by it): custom objects and page
layouts, report builder reports, field access rules, price books, signed quotes and their
signatures, privacy settings and requests, consent events, and call recordings. The worker gets
what a restore needs on each (and USAGE on its id sequence), plus read, update and delete on rows
elsewhere that point at them, which a replace clears first.

Every grant this migration makes is noted in company_backup_worker_grants (kind "table_0480" or
"sequence_0480"), so downgrade revokes exactly those and nothing granted before.

Revision ID: 0480
Revises: 0450
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0480"
down_revision: str = "0450"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "call_intel_settings",
    "call_recordings",
    "crm_consent_events",
    "crm_custom_objects",
    "crm_custom_record_links",
    "crm_custom_records",
    "crm_discount_limits",
    "crm_field_rules",
    "crm_page_layouts",
    "crm_price_book_entries",
    "crm_price_book_links",
    "crm_price_books",
    "crm_quote_esign",
    "crm_quote_signatures",
    "crm_report_pins",
    "crm_reports",
    "privacy_requests",
    "privacy_settings",
)
TABLE_KIND = "table_0480"
SEQUENCE_KIND = "sequence_0480"


def _grant_missing(table: str, privilege: str) -> None:
    op.execute(
        f"""DO $$ BEGIN
          IF to_regclass('public.{table}') IS NOT NULL
             AND NOT has_table_privilege('janus_worker', 'public.{table}', '{privilege}') THEN
            EXECUTE 'GRANT {privilege} ON public.{table} TO janus_worker';
            INSERT INTO company_backup_worker_grants(object, privilege, kind)
              VALUES ('{table}', '{privilege}', '{TABLE_KIND}');
          END IF;
        END $$"""
    )


def _sequence_grants(table: str) -> None:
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
              VALUES (seq, 'USAGE', '{SEQUENCE_KIND}');
          END IF;
        END $$"""
    )


def upgrade() -> None:
    for table in TABLES:
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            _grant_missing(table, privilege)
        _sequence_grants(table)
    listed = ", ".join(f"'{table}'" for table in TABLES)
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
                  VALUES (dep.name, priv, '{TABLE_KIND}');
              END IF;
            END LOOP;
          END LOOP;
        END $$"""
    )


def downgrade() -> None:
    op.execute(
        f"""DO $$ DECLARE g record; BEGIN
          FOR g IN SELECT object, privilege, kind FROM company_backup_worker_grants
                    WHERE kind IN ('{TABLE_KIND}', '{SEQUENCE_KIND}') LOOP
            IF g.kind = '{SEQUENCE_KIND}' THEN
              EXECUTE format('REVOKE USAGE ON SEQUENCE %s FROM janus_worker', g.object);
            ELSIF to_regclass(g.object) IS NOT NULL THEN
              EXECUTE format('REVOKE %s ON %s FROM janus_worker', g.privilege, g.object);
            END IF;
          END LOOP;
          DELETE FROM company_backup_worker_grants
           WHERE kind IN ('{TABLE_KIND}', '{SEQUENCE_KIND}');
        END $$"""
    )
