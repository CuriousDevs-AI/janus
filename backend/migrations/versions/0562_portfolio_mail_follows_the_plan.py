"""The weekly Portfolio email and red alerts follow the plan

`add_owner_portfolio_defaults()` (0071) turned both on for every owner who had never chosen, on
any plan, and the worker sent them without asking the plan. The defaults now take the plans that
include each one (None: every plan, when plan limits are off), so an owner on a plan without it
gets no row until the plan includes it. `my_plans()` gives the plans of the companies the person
(app.user_id) belongs to, so the worker and the settings read whether the plan includes them.
"""

from alembic import op

revision = "0562"
down_revision = "0561"

# The first Monday 9:00 in India after now, as portfolio.digest.next_due works it out.
NEXT_MONDAY = (
    "(date_trunc('week', now() AT TIME ZONE 'Asia/Kolkata') + interval '7 days 9 hours')"
    " AT TIME ZONE 'Asia/Kolkata'"
)


def upgrade() -> None:
    op.execute("DROP FUNCTION public.add_owner_portfolio_defaults()")
    op.execute(f"""CREATE FUNCTION public.add_owner_portfolio_defaults(
        digest_plans text[], alert_plans text[])
      RETURNS integer
      LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      DECLARE
        digests integer;
        alerts integer;
      BEGIN
        CREATE TEMP TABLE IF NOT EXISTS owners_without_settings (user_id bigint, plans text[])
          ON COMMIT DROP;
        INSERT INTO owners_without_settings
          SELECT m.user_id, array_agg(DISTINCT u.plan) FROM public.memberships m
          JOIN public.roles r ON r.id = m.role_id AND r.name = 'owner'
          JOIN public.users p ON p.id = m.user_id
            AND p.deleted_at IS NULL AND p.email_verified_at IS NOT NULL
          CROSS JOIN LATERAL public.plan_usage(m.tenant_id) u
          WHERE m.status = 'active'
          GROUP BY m.user_id;
        INSERT INTO public.portfolio_digests (user_id, enabled, next_due_at)
          SELECT o.user_id, true, {NEXT_MONDAY} FROM owners_without_settings o
          WHERE NOT EXISTS (SELECT 1 FROM public.portfolio_digests d WHERE d.user_id = o.user_id)
            AND (digest_plans IS NULL OR o.plans && digest_plans)
          ON CONFLICT (user_id) DO NOTHING;
        GET DIAGNOSTICS digests = ROW_COUNT;
        -- The first check only notes what is red, so turning alerts on sends no old news.
        INSERT INTO public.portfolio_alerts (user_id, enabled, red, next_check_at)
          SELECT o.user_id, true, '[]'::jsonb, now() FROM owners_without_settings o
          WHERE NOT EXISTS (SELECT 1 FROM public.portfolio_alerts a WHERE a.user_id = o.user_id)
            AND (alert_plans IS NULL OR o.plans && alert_plans)
          ON CONFLICT (user_id) DO NOTHING;
        GET DIAGNOSTICS alerts = ROW_COUNT;
        DROP TABLE owners_without_settings;
        RETURN digests + alerts;
      END
    $$""")
    op.execute(
        "REVOKE ALL ON FUNCTION public.add_owner_portfolio_defaults(text[], text[]) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.add_owner_portfolio_defaults(text[], text[])"
        " TO janus_worker"
    )
    op.execute("""CREATE FUNCTION public.my_plans()
      RETURNS SETOF text
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT u.plan FROM public.memberships m
      CROSS JOIN LATERAL public.plan_usage(m.tenant_id) u
      WHERE m.user_id = public.app_user() AND m.status = 'active'
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.my_plans() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.my_plans() TO janus_app, janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.my_plans()")
    op.execute("DROP FUNCTION public.add_owner_portfolio_defaults(text[], text[])")
    op.execute(f"""CREATE FUNCTION public.add_owner_portfolio_defaults()
      RETURNS integer
      LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      DECLARE
        digests integer;
        alerts integer;
      BEGIN
        CREATE TEMP TABLE IF NOT EXISTS owners_without_settings (user_id bigint) ON COMMIT DROP;
        INSERT INTO owners_without_settings
          SELECT DISTINCT m.user_id FROM public.memberships m
          JOIN public.roles r ON r.id = m.role_id AND r.name = 'owner'
          JOIN public.users u ON u.id = m.user_id
            AND u.deleted_at IS NULL AND u.email_verified_at IS NOT NULL
          WHERE m.status = 'active';
        INSERT INTO public.portfolio_digests (user_id, enabled, next_due_at)
          SELECT o.user_id, true, {NEXT_MONDAY} FROM owners_without_settings o
          WHERE NOT EXISTS (SELECT 1 FROM public.portfolio_digests d WHERE d.user_id = o.user_id)
          ON CONFLICT (user_id) DO NOTHING;
        GET DIAGNOSTICS digests = ROW_COUNT;
        -- The first check only notes what is red, so turning alerts on sends no old news.
        INSERT INTO public.portfolio_alerts (user_id, enabled, red, next_check_at)
          SELECT o.user_id, true, '[]'::jsonb, now() FROM owners_without_settings o
          WHERE NOT EXISTS (SELECT 1 FROM public.portfolio_alerts a WHERE a.user_id = o.user_id)
          ON CONFLICT (user_id) DO NOTHING;
        GET DIAGNOSTICS alerts = ROW_COUNT;
        DROP TABLE owners_without_settings;
        RETURN digests + alerts;
      END
    $$""")
    op.execute("REVOKE ALL ON FUNCTION public.add_owner_portfolio_defaults() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.add_owner_portfolio_defaults() TO janus_worker")
