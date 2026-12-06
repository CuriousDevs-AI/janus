"""A lead's next follow-up follows every open task on it

leads.next_follow_up_on is the India date of the lead's earliest open task. Only tasks made
through the CRM's own screens set it; tasks made by automations, booking links, calls and the
AI did not, so leads with tasks due showed "Not set" and were missing from overdue follow-ups.
The database now keeps the date whenever a task on a lead is added, moved, done or removed,
whoever writes it, and leads with open tasks that were out of step are put right. A lost lead
has none.
"""

from alembic import op

revision = "0533"
down_revision = "0532"

EARLIEST = """
    CASE WHEN l.stage = 'lost' THEN NULL ELSE (
        SELECT (min(a.due_at) AT TIME ZONE 'Asia/Kolkata')::date
        FROM public.crm_activities a
        WHERE a.tenant_id = l.tenant_id AND a.lead_id = l.id AND a.completed_at IS NULL
          AND a.deleted_at IS NULL AND a.due_at IS NOT NULL
    ) END
"""


def upgrade() -> None:
    op.execute(
        f"""CREATE FUNCTION public.crm_lead_follow_up_sync(p_tenant bigint, p_lead bigint)
      RETURNS void LANGUAGE sql SET search_path = pg_catalog, public AS $$
        UPDATE public.leads l SET next_follow_up_on = {EARLIEST}
        WHERE l.tenant_id = p_tenant AND l.id = p_lead
          AND l.next_follow_up_on IS DISTINCT FROM {EARLIEST}
      $$"""
    )
    op.execute(
        """CREATE FUNCTION public.crm_activity_follow_up() RETURNS trigger
      LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
      BEGIN
        IF TG_OP <> 'INSERT' AND OLD.lead_id IS NOT NULL THEN
          PERFORM public.crm_lead_follow_up_sync(OLD.tenant_id, OLD.lead_id);
        END IF;
        IF TG_OP <> 'DELETE' AND NEW.lead_id IS NOT NULL
           AND (TG_OP = 'INSERT' OR NEW.lead_id IS DISTINCT FROM OLD.lead_id) THEN
          PERFORM public.crm_lead_follow_up_sync(NEW.tenant_id, NEW.lead_id);
        END IF;
        RETURN NULL;
      END $$"""
    )
    op.execute(
        "CREATE TRIGGER crm_activity_follow_up AFTER INSERT OR DELETE OR UPDATE OF"
        " lead_id, due_at, completed_at, deleted_at ON crm_activities"
        " FOR EACH ROW EXECUTE FUNCTION public.crm_activity_follow_up()"
    )
    op.execute(
        f"""UPDATE leads l SET next_follow_up_on = {EARLIEST}
        WHERE l.next_follow_up_on IS DISTINCT FROM {EARLIEST}
          AND EXISTS (
            SELECT 1 FROM crm_activities a
            WHERE a.tenant_id = l.tenant_id AND a.lead_id = l.id AND a.completed_at IS NULL
              AND a.deleted_at IS NULL AND a.due_at IS NOT NULL)"""
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS crm_activity_follow_up ON crm_activities")
    op.execute("DROP FUNCTION IF EXISTS public.crm_activity_follow_up()")
    op.execute("DROP FUNCTION IF EXISTS public.crm_lead_follow_up_sync(bigint, bigint)")
