"""Workflows that start on their own clock, tell people in the bell, and follow lead stages.

- automation_scans: one row per switched-on workflow that starts from time ("no activity for N
  days" on leads or deals, or a schedule). The worker claims one that is due
  (claim_automation_scan), looks at a batch of records after its cursor, and moves the cursor on, so
  a company with many leads is scanned a batch at a time and other companies are never held up.
- automation_trigger_marks: what each such workflow last started a run for, per record: the quiet
  stretch (the record's last touch) or the schedule's slot. A run starts only when the mark is new,
  so a quiet lead starts a workflow once per quiet stretch, and a schedule once per slot.
- automation_lead_changes: a lead's stage moved (by anyone, any screen, an import or a workflow),
  written by a trigger on leads only while the company has a switched-on "lead stage changed"
  workflow. The worker turns each into runs and removes it.
- notification_events gains two kinds: "automation" (a workflow's Notify a person step) and
  "workflow_approval" (a run is waiting for your approval).

Revision ID: 0290
Revises: 0289
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0290"
down_revision: str = "0289"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT = "tenant_id = app_tenant()"
OLD_KINDS = "'lead_assigned', 'quote_viewed', 'quote_accepted', 'quote_declined'"
NEW_KINDS = OLD_KINDS + ", 'automation', 'workflow_approval'"
TIME_TRIGGERS = "'lead_quiet', 'deal_quiet', 'schedule', 'schedule_leads', 'schedule_deals'"

CLAIM_SCAN = f"""CREATE FUNCTION public.claim_automation_scan(as_of timestamptz)
  RETURNS TABLE(workflow_id bigint, tenant_id bigint)
  LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
#variable_conflict use_column
BEGIN
  -- Every switched-on workflow that starts from time has a row; a new one is due at once.
  INSERT INTO public.automation_scans (tenant_id, workflow_id, next_scan_at)
  SELECT w.tenant_id, w.id, as_of FROM public.automation_workflows w
  JOIN public.automation_workflow_versions v
    ON v.workflow_id = w.id AND v.version = w.live_version
  WHERE w.status = 'active' AND v.trigger->>'type' IN ({TIME_TRIGGERS})
  ON CONFLICT ON CONSTRAINT uq_automation_scans_workflow DO NOTHING;
  RETURN QUERY
  SELECT s.workflow_id, s.tenant_id FROM public.automation_scans s
  JOIN public.automation_workflows w ON w.id = s.workflow_id
  WHERE s.next_scan_at <= as_of AND w.status = 'active'
    AND NOT EXISTS (
      SELECT 1 FROM public.business_workspaces b
      WHERE b.id = w.workspace_id AND b.status <> 'active'
    )
  ORDER BY s.next_scan_at, s.workflow_id LIMIT 1 FOR UPDATE OF s SKIP LOCKED;
END $$"""

CLAIM_CHANGES = """CREATE FUNCTION public.claim_automation_lead_changes(most integer)
  RETURNS TABLE(id bigint, tenant_id bigint, lead_id bigint, from_stage varchar,
                to_stage varchar, depth smallint)
  LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
  DELETE FROM public.automation_lead_changes c
  WHERE c.id IN (
    SELECT p.id FROM public.automation_lead_changes p ORDER BY p.id LIMIT most
    FOR UPDATE SKIP LOCKED
  )
  RETURNING c.id, c.tenant_id, c.lead_id, c.from_stage, c.to_stage, c.depth
$$"""

# Written by the database itself, so every way a lead's stage moves is seen (the lead screen, the
# board, a bulk change, an import, the AI, another workflow), and only while a company has a
# switched-on workflow that starts from it. The run depth set by the worker rides along, so two
# workflows that move each other's stages stop after a few rounds.
LEAD_TRIGGER_FN = """CREATE FUNCTION public.automation_lead_stage_changed()
  RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM public.automation_workflows w
    JOIN public.automation_workflow_versions v
      ON v.workflow_id = w.id AND v.version = w.live_version
    WHERE w.tenant_id = NEW.tenant_id AND w.status = 'active'
      AND v.trigger->>'type' = 'lead_stage_changed'
  ) THEN
    INSERT INTO public.automation_lead_changes (tenant_id, lead_id, from_stage, to_stage, depth)
    VALUES (
      NEW.tenant_id, NEW.id, OLD.stage, NEW.stage,
      COALESCE(NULLIF(current_setting('janus.workflow_depth', true), ''), '0')::smallint
    );
  END IF;
  RETURN NULL;
END $$"""


def _tenant_table(name: str) -> None:
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_rows ON {name} USING ({TENANT}) WITH CHECK ({TENANT})")


def upgrade() -> None:
    op.execute("ALTER TABLE notification_events DROP CONSTRAINT ck_notification_events_kind")
    op.execute(
        "ALTER TABLE notification_events ADD CONSTRAINT ck_notification_events_kind "
        f"CHECK (kind IN ({NEW_KINDS}))"
    )

    op.create_table(
        "automation_scans",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "workflow_id",
            sa.BigInteger,
            sa.ForeignKey("automation_workflows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # The live version this state belongs to: publishing again starts afresh.
        sa.Column("version", sa.Integer),
        sa.Column(
            "next_scan_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        # The last record id looked at in the current pass (0: start of a pass).
        sa.Column("cursor", sa.BigInteger, server_default="0", nullable=False),
        # A schedule's slot being started now, and the last one finished.
        sa.Column("slot_at", sa.DateTime(timezone=True)),
        sa.Column("done_slot_at", sa.DateTime(timezone=True)),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("workflow_id", name="uq_automation_scans_workflow"),
    )
    op.create_index("ix_automation_scans_due", "automation_scans", ["next_scan_at"])
    _tenant_table("automation_scans")

    op.create_table(
        "automation_trigger_marks",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "workflow_id",
            sa.BigInteger,
            sa.ForeignKey("automation_workflows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # lead, deal, or summary (a schedule's one run with no record: record_id 0).
        sa.Column("record_kind", sa.String(10), nullable=False),
        sa.Column("record_id", sa.BigInteger, nullable=False),
        # The quiet stretch's last touch, or the schedule's slot, as UTC ISO text.
        sa.Column("mark", sa.String(40), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "workflow_id", "record_kind", "record_id", name="uq_automation_trigger_marks_record"
        ),
    )
    _tenant_table("automation_trigger_marks")

    op.create_table(
        "automation_lead_changes",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("lead_id", sa.BigInteger, nullable=False),
        sa.Column("from_stage", sa.String(30), nullable=False),
        sa.Column("to_stage", sa.String(30), nullable=False),
        sa.Column("depth", sa.SmallInteger, server_default="0", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    _tenant_table("automation_lead_changes")
    op.execute(LEAD_TRIGGER_FN)
    op.execute(
        "CREATE TRIGGER trg_automation_lead_stage AFTER UPDATE OF stage ON leads "
        "FOR EACH ROW WHEN (OLD.stage IS DISTINCT FROM NEW.stage) "
        "EXECUTE FUNCTION public.automation_lead_stage_changed()"
    )
    op.execute("REVOKE ALL ON FUNCTION public.automation_lead_stage_changed() FROM PUBLIC")

    op.execute(CLAIM_SCAN)
    op.execute(CLAIM_CHANGES)
    for fn in ("claim_automation_scan(timestamptz)", "claim_automation_lead_changes(integer)"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{fn} TO janus_worker")

    # The worker keeps the scans and marks; the app only reads them (the editor's next run time).
    op.execute("GRANT SELECT, UPDATE ON automation_scans TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE ON automation_trigger_marks TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE automation_trigger_marks_id_seq TO janus_worker")
    op.execute("GRANT SELECT ON automation_scans TO janus_app")
    # An Update the deal step changes a deal from the worker through the deal service: it reads
    # the deal's pricing lines (a priced deal's value comes from them), writes the deal's history,
    # clears credit splits on a hand-over, and asks for the lead's score to be worked out again.
    op.execute("GRANT SELECT ON crm_deal_items TO janus_worker")
    op.execute("GRANT INSERT ON crm_deal_history TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_deal_history_id_seq TO janus_worker")
    op.execute("GRANT DELETE ON crm_deal_splits TO janus_worker")
    op.execute("GRANT INSERT ON crm_jobs TO janus_worker")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE crm_jobs_id_seq TO janus_worker")


def downgrade() -> None:
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE crm_jobs_id_seq FROM janus_worker")
    op.execute("REVOKE INSERT ON crm_jobs FROM janus_worker")
    op.execute("REVOKE DELETE ON crm_deal_splits FROM janus_worker")
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE crm_deal_history_id_seq FROM janus_worker")
    op.execute("REVOKE INSERT ON crm_deal_history FROM janus_worker")
    op.execute("REVOKE SELECT ON crm_deal_items FROM janus_worker")
    op.execute("REVOKE SELECT ON automation_scans FROM janus_app")
    op.execute("DROP FUNCTION IF EXISTS public.claim_automation_lead_changes(integer)")
    op.execute("DROP FUNCTION IF EXISTS public.claim_automation_scan(timestamptz)")
    op.execute("DROP TRIGGER IF EXISTS trg_automation_lead_stage ON leads")
    op.execute("DROP FUNCTION IF EXISTS public.automation_lead_stage_changed()")
    op.drop_table("automation_lead_changes")
    op.drop_table("automation_trigger_marks")
    op.drop_table("automation_scans")
    # The table is forced under row-level security even for its owner; lifted for this pass.
    op.execute("ALTER TABLE notification_events NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM notification_events WHERE kind IN ('automation', 'workflow_approval')")
    op.execute("ALTER TABLE notification_events FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE notification_events DROP CONSTRAINT ck_notification_events_kind")
    op.execute(
        "ALTER TABLE notification_events ADD CONSTRAINT ck_notification_events_kind "
        f"CHECK (kind IN ({OLD_KINDS}))"
    )
