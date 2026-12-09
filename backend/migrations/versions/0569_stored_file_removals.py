"""Stored files of deleted records are removed until they are gone

A document's file was removed after the delete committed, and any failure but a missing file
(a read-only or failing disk) was ignored: the row was gone, the file stayed, and nothing said so.
Each file to remove is now a stored_file_removals row written with the delete. The file is
removed right after the commit; claim_file_removals() hands the worker the rows that are due,
moving each one's next try ten minutes on, and the worker deletes a row once its file is gone.
"""

from alembic import op

revision = "0569"
down_revision = "0568"


def upgrade() -> None:
    op.execute("""CREATE TABLE stored_file_removals (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
      tenant_id bigint NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
      storage_key varchar(500) NOT NULL,
      tries integer NOT NULL DEFAULT 0,
      next_try_at timestamptz NOT NULL DEFAULT now(),
      created_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("CREATE INDEX ix_stored_file_removals_tenant_id ON stored_file_removals (tenant_id)")
    op.execute("CREATE INDEX ix_stored_file_removals_due ON stored_file_removals (next_try_at)")
    op.execute("ALTER TABLE stored_file_removals ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE stored_file_removals FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_access ON stored_file_removals USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT ON stored_file_removals TO janus_app")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE stored_file_removals_id_seq TO janus_app")
    op.execute("GRANT SELECT, DELETE ON stored_file_removals TO janus_worker")
    op.execute("""CREATE FUNCTION public.claim_file_removals(batch integer)
      RETURNS TABLE(id bigint, tenant_id bigint, storage_key varchar, tries integer)
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      UPDATE public.stored_file_removals r
         SET tries = r.tries + 1, next_try_at = now() + interval '10 minutes'
       WHERE r.id IN (
         SELECT x.id FROM public.stored_file_removals x
          WHERE x.next_try_at <= now()
          ORDER BY x.next_try_at LIMIT batch FOR UPDATE SKIP LOCKED)
      RETURNING r.id, r.tenant_id, r.storage_key, r.tries
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.claim_file_removals(integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_file_removals(integer) TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.claim_file_removals(integer)")
    op.execute("DROP TABLE stored_file_removals")
