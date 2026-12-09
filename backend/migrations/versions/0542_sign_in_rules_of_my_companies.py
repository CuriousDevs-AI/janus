"""The sign-in rules of each of the signed-in person's companies

The Portfolio reads and changes a person's other companies from the one session they signed in
with, so it applies the rules a switch to each would meet (auth/reach.py): single sign-on
required, and approved networks. Those sit on rows a company sees only for itself (tenants,
sso_settings); this function gives the app, in one query, the rules of the companies the
signed-in person is an active member of, and whether they are an Owner there.
"""

from alembic import op

revision = "0542"
down_revision = "0541"


def upgrade() -> None:
    op.execute("""CREATE FUNCTION public.app_my_sign_in_rules()
      RETURNS TABLE (
        tenant_id bigint, owner boolean, password_allowed boolean, networks_on boolean,
        networks jsonb
      )
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT t.id, r.name = 'owner', public.sso_password_allowed(t.id), t.ip_allowlist_enabled,
             t.ip_allowlist
        FROM public.memberships m
        JOIN public.tenants t ON t.id = m.tenant_id
        JOIN public.roles r ON r.id = m.role_id
       WHERE m.user_id = public.app_user() AND m.status = 'active'
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.app_my_sign_in_rules() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.app_my_sign_in_rules() TO janus_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.app_my_sign_in_rules()")
