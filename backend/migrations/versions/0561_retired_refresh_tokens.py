"""Refresh tokens a session rotated away from are kept, so one presented again ends the session

refresh() kept only the current hash, so a replayed old token found no row and the session it came
from could not be told. session_retired_refreshes keeps each rotated hash until its session goes
(ON DELETE CASCADE). The person reads only their own (as sessions); refresh_reused(), like
refresh_user(), resolves a presented token before any sign-in context exists and returns only the
session and person it belonged to.
"""

from alembic import op

revision = "0561"
down_revision = "0560"


def upgrade() -> None:
    op.execute(
        """CREATE TABLE session_retired_refreshes (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            session_id bigint NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            user_id bigint NOT NULL,
            refresh_hash varchar(64) NOT NULL UNIQUE,
            retired_at timestamptz NOT NULL DEFAULT now()
        )"""
    )
    op.execute(
        "CREATE INDEX ix_session_retired_refreshes_session_id "
        "ON session_retired_refreshes (session_id)"
    )
    op.execute("ALTER TABLE session_retired_refreshes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE session_retired_refreshes FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY own_retired ON session_retired_refreshes "
        "USING (user_id = app_user()) WITH CHECK (user_id = app_user())"
    )
    op.execute("REVOKE ALL ON session_retired_refreshes FROM janus_app")
    op.execute("GRANT SELECT, INSERT ON session_retired_refreshes TO janus_app")
    op.execute("""CREATE FUNCTION public.refresh_reused(token_hash text)
        RETURNS TABLE(session_id bigint, user_id bigint, retired_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        SELECT r.session_id, r.user_id, r.retired_at FROM public.session_retired_refreshes r
        WHERE r.refresh_hash = token_hash
        $$""")
    op.execute("REVOKE ALL ON FUNCTION public.refresh_reused(text) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.refresh_reused(text) TO janus_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.refresh_reused(text)")
    op.execute("DROP TABLE session_retired_refreshes")
