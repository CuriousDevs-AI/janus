"""Retired refresh tokens are pruned once they can no longer be used

session_retired_refreshes (0561) kept one row per refresh until its session row went, and nothing
deletes sessions, so it grew by one row per refresh for good. A retired token only matters while
its session could still be refreshed: sessions last 30 days from sign-in and are not extended, and
an expired or ended session refuses every token anyway. `prune_retired_refreshes()` deletes, a
batch at a time, the rows older than that and the rows of sessions that are expired or ended. The
worker runs it; it is the only way rows are deleted.
"""

from alembic import op

revision = "0563"
down_revision = "0562"


def upgrade() -> None:
    op.execute(
        "CREATE INDEX ix_session_retired_refreshes_retired_at "
        "ON session_retired_refreshes (retired_at)"
    )
    op.execute("""CREATE FUNCTION public.prune_retired_refreshes(batch integer) RETURNS integer
      LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH due AS (
        (SELECT r.id FROM public.session_retired_refreshes r
          WHERE r.retired_at < now() - interval '30 days' LIMIT batch)
        UNION
        (SELECT r.id FROM public.session_retired_refreshes r
          JOIN public.sessions s ON s.id = r.session_id
          WHERE s.expires_at <= now() OR s.revoked_at IS NOT NULL LIMIT batch)
      ), gone AS (
        DELETE FROM public.session_retired_refreshes
        WHERE id IN (SELECT id FROM due LIMIT batch) RETURNING 1
      )
      SELECT count(*)::integer FROM gone
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.prune_retired_refreshes(integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.prune_retired_refreshes(integer) TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.prune_retired_refreshes(integer)")
    op.execute("DROP INDEX ix_session_retired_refreshes_retired_at")
