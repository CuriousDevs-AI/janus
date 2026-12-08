"""The plan counts real companies only, not sandboxes

`plan_usage(tenant)` (0077) counted every company the Owner owns, so a live sandbox (a copy for
trying things, backup/sandbox.py) took a company place, and its people seats, on the plan, and
refused a real company the plan had room for. Sandboxes, live or deleted, are left out.
"""

from alembic import op

revision = "0535"
down_revision = "0534"

FUNCTION = """CREATE OR REPLACE FUNCTION public.plan_usage(t bigint)
      RETURNS TABLE(account bigint, plan text, companies int, seats int)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH owner AS (
        SELECT m.user_id, coalesce(p.plan, 'free') AS plan
        FROM public.memberships m
        JOIN public.roles r ON r.id = m.role_id AND r.tenant_id IS NULL AND r.name = 'owner'
        LEFT JOIN public.account_plans p ON p.user_id = m.user_id
        WHERE m.tenant_id = t AND m.status = 'active'
        ORDER BY CASE coalesce(p.plan, 'free')
          WHEN 'enterprise' THEN 3 WHEN 'growth' THEN 2 WHEN 'startup' THEN 1 ELSE 0 END DESC, m.id
        LIMIT 1
      ), owned AS (
        SELECT m.tenant_id FROM public.memberships m
        JOIN public.roles r ON r.id = m.role_id AND r.tenant_id IS NULL AND r.name = 'owner'
        WHERE m.user_id = (SELECT user_id FROM owner) AND m.status = 'active'%s
      )
      SELECT o.user_id, o.plan,
        (SELECT count(*) FROM owned)::int,
        ((SELECT count(*) FROM public.memberships m
            WHERE m.tenant_id IN (SELECT tenant_id FROM owned) AND m.status = 'active')
         + (SELECT count(*) FROM public.invitations i
            WHERE i.tenant_id IN (SELECT tenant_id FROM owned) AND i.used_at IS NULL
              AND i.revoked_at IS NULL AND i.expires_at > now()))::int
      FROM owner o
    $$"""

NOT_SANDBOX = """
          AND m.tenant_id NOT IN (SELECT s.tenant_id FROM public.company_sandboxes s)"""


def upgrade() -> None:
    op.execute(FUNCTION % NOT_SANDBOX)


def downgrade() -> None:
    op.execute(FUNCTION % "")
