"""The Portfolio leaves out sandbox companies

A sandbox is a copy of a company for trying things (backup/sandbox.py); counted in the Portfolio it
reads as another company and, once copied, doubles the group's money. Which companies are
sandboxes sits in company_sandboxes, which a company sees only for itself and its own sandbox, so
from one company the Portfolio could not tell another's sandbox. This function gives the app and
the worker only the ids of the sandbox companies the signed-in person belongs to.
"""

from alembic import op

revision = "0534"
down_revision = "0533"


def upgrade() -> None:
    op.execute("""CREATE FUNCTION public.app_my_sandboxes()
      RETURNS SETOF bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT s.tenant_id FROM public.company_sandboxes s
      WHERE EXISTS (
        SELECT 1 FROM public.memberships m
        WHERE m.tenant_id = s.tenant_id AND m.user_id = public.app_user()
      )
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.app_my_sandboxes() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.app_my_sandboxes() TO janus_app, janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.app_my_sandboxes()")
