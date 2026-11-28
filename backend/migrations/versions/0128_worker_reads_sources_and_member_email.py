"""Ingestion roles: the worker reads its source connection, finds members by email without
reading users, and raw_events partitions are reached only through their parent table.

Leads take their workspace from the source connection they arrived on, so the worker reads
source_connections. A CSV row may name its owner by email; app_member_for_email answers with that
person's id only if they are an active member of the current company, so the worker never needs to
read the users table (which holds password hashes).

0109 granted the app and worker roles each daily raw_events partition directly. Postgres checks
only the parent's privileges for reads and writes through raw_events, so those grants were never
needed; they let a role open a partition by name. They are taken back, and new partitions no
longer get them.

Revision ID: 0128
Revises: 0127
"""

from alembic import op

revision: str = "0128"
down_revision: str = "0127"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON source_connections TO janus_worker")
    PARTITIONS = """
      CREATE OR REPLACE FUNCTION public.ensure_raw_event_partitions() RETURNS void
      LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      DECLARE day date; part text;
      BEGIN
        FOR offset_day IN -1..7 LOOP
          day := (now() AT TIME ZONE 'UTC')::date + offset_day;
          part := 'raw_events_' || to_char(day, 'YYYYMMDD');
          IF to_regclass('public.' || part) IS NOT NULL THEN CONTINUE; END IF;
          PERFORM pg_advisory_xact_lock(hashtextextended('partition:' || part, 0));
          IF to_regclass('public.' || part) IS NOT NULL THEN CONTINUE; END IF;
          EXECUTE format('CREATE TABLE public.%I PARTITION OF public.raw_events '
                         'FOR VALUES FROM (%L) TO (%L)', part, day, day + 1);
          EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', part);
          EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', part);
          EXECUTE format('CREATE POLICY tenant_only ON public.%I '
                         'USING (tenant_id = public.app_tenant()) '
                         'WITH CHECK (tenant_id = public.app_tenant())', part);
          EXECUTE format('REVOKE ALL ON public.%I FROM PUBLIC, janus_app, janus_worker', part);
        END LOOP;
      END $$"""
    op.execute(PARTITIONS)
    op.execute("""DO $$
      DECLARE r record;
      BEGIN
        FOR r IN SELECT inhrelid::regclass::text AS part
                 FROM pg_inherits WHERE inhparent = 'public.raw_events'::regclass
        LOOP
          EXECUTE format('REVOKE ALL ON %s FROM janus_app, janus_worker', r.part);
        END LOOP;
      END $$""")
    op.execute(
        """
        CREATE FUNCTION public.app_member_for_email(address text) RETURNS bigint
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path TO 'pg_catalog', 'public'
        AS $$
          SELECT u.id
          FROM public.users u
          JOIN public.memberships m ON m.user_id = u.id
          WHERE m.tenant_id = public.app_tenant()
            AND m.status = 'active'
            AND u.deleted_at IS NULL
            AND lower(u.email) = lower(btrim(address))
          LIMIT 1
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION public.app_member_for_email(text) FROM PUBLIC")
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.app_member_for_email(text) TO janus_app, janus_worker"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.app_member_for_email(text)")
    op.execute("REVOKE SELECT ON source_connections FROM janus_worker")
