"""Sequences that really run: versioned WhatsApp, email, call and task steps, enrolments with a
status and a stop reason, step executions that make every send happen exactly once, and what the
worker needs to carry them out.

- crm_email_sequences becomes crm_sequences. `status` (draft, active, paused, archived) replaces
  the overloaded `active` flag (a pause and a delete both stored false; old false rows become
  archived). New: owner, visibility (private or company), CRM workspace, settings (send window,
  days, stop rules, which number and mailbox), version, archived_at.
- crm_sequence_steps replaces the JSON `steps` list: one row per step and version, so people
  already enrolled keep the version they started on. Old JSON steps become email steps whose
  template is copied into the shared message_templates library; steps whose template is gone are
  dropped (nothing was ever sent from them: nothing ran sequences).
- crm_sequence_enrollments: the version, owner (who sends go out as), status with a stop or pause
  reason, the lead stage at enrolment, the call task being waited on, and one live enrolment per
  contact and sequence (history is kept instead of restarting a finished one).
- crm_sequence_step_executions: the step, kind, chat message or activity it made, errors, and
  when the customer replied. The unique (enrollment_id, step_index) is the exactly-once key.
- claim_sequence_enrollment() hands the worker one due enrolment at a time across companies
  (SKIP LOCKED), like the other claim_*() functions; tenants_with_live_sequences() lists the
  companies the periodic stop check visits.

Revision ID: 0138
Revises: 0137
"""

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0138"
down_revision: str = "0137"
branch_labels = None
depends_on = None

STEP_KINDS = "('email', 'whatsapp', 'call', 'task')"
ENROLLMENT_STATUS = "('active', 'paused', 'completed', 'stopped', 'failed')"
EXECUTION_STATUS = "('sent', 'failed', 'skipped', 'task_open', 'task_done')"


def _sequences(table: str, verb: str, role: str) -> None:
    action = f"GRANT USAGE, SELECT ON SEQUENCE %I TO {role}"
    if verb == "revoke":
        action = f"REVOKE USAGE, SELECT ON SEQUENCE %I FROM {role}"
    op.execute(
        f"""DO $$ DECLARE s text; BEGIN
          FOR s IN SELECT seq.relname FROM pg_class seq
            JOIN pg_depend d ON d.objid = seq.oid AND d.deptype IN ('a', 'i')
            JOIN pg_class t ON t.oid = d.refobjid
            WHERE seq.relkind = 'S' AND t.relname = '{table}'
          LOOP EXECUTE format('{action}', s); END LOOP;
        END $$"""
    )


def upgrade() -> None:
    bind = op.get_bind()
    # --- Sequences -------------------------------------------------------------------------
    op.rename_table("crm_email_sequences", "crm_sequences")
    op.execute("ALTER INDEX ix_crm_email_sequences_tenant_id RENAME TO ix_crm_sequences_tenant_id")
    op.add_column(
        "crm_sequences",
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
    )
    op.add_column("crm_sequences", sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id")))
    op.add_column(
        "crm_sequences",
        sa.Column("visibility", sa.String(10), nullable=False, server_default="company"),
    )
    op.add_column(
        "crm_sequences",
        sa.Column("crm_id", sa.BigInteger, sa.ForeignKey("crm_workspaces.id")),
    )
    op.add_column(
        "crm_sequences",
        sa.Column("settings", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column(
        "crm_sequences", sa.Column("version", sa.Integer, nullable=False, server_default="1")
    )
    op.add_column("crm_sequences", sa.Column("archived_at", sa.DateTime(timezone=True)))
    op.execute(
        "UPDATE crm_sequences SET status = CASE WHEN active THEN 'active' ELSE 'archived' END, "
        "owner_id = (SELECT u.id FROM users u WHERE u.id = created_by), "
        "archived_at = CASE WHEN active THEN NULL ELSE updated_at END"
    )
    op.create_check_constraint(
        "ck_crm_sequences_status",
        "crm_sequences",
        "status IN ('draft', 'active', 'paused', 'archived')",
    )
    op.create_check_constraint(
        "ck_crm_sequences_visibility", "crm_sequences", "visibility IN ('private', 'company')"
    )
    op.create_index("ix_crm_sequences_tenant_status", "crm_sequences", ["tenant_id", "status"])

    # --- Steps -----------------------------------------------------------------------------
    op.create_table(
        "crm_sequence_steps",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger, nullable=False),
        sa.Column(
            "sequence_id",
            sa.BigInteger,
            sa.ForeignKey("crm_sequences.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("delay_minutes", sa.Integer, nullable=False, server_default="0"),
        sa.Column(
            "template_id",
            sa.BigInteger,
            sa.ForeignKey("message_templates.id", ondelete="SET NULL"),
        ),
        sa.Column("config", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(f"kind IN {STEP_KINDS}", name="ck_crm_sequence_steps_kind"),
        sa.CheckConstraint("delay_minutes >= 0", name="ck_crm_sequence_steps_delay"),
        sa.UniqueConstraint("sequence_id", "version", "position", name="uq_crm_sequence_steps"),
    )
    op.create_index("ix_crm_sequence_steps_tenant", "crm_sequence_steps", ["tenant_id"])

    # Old JSON steps: each becomes an email step on a copy of its template in the shared library.
    old = bind.execute(
        sa.text("SELECT id, tenant_id, created_by, steps FROM crm_sequences ORDER BY id")
    ).all()
    dropped = 0
    for sequence_id, tenant_id, created_by, steps in old:
        position = 0
        for step in steps if isinstance(steps, list) else []:
            try:
                template_id = int(str(step.get("templateId", "")))
            except ValueError:
                dropped += 1
                continue
            source = bind.execute(
                sa.text(
                    "SELECT name, subject, body_html FROM crm_email_templates "
                    "WHERE id = :i AND tenant_id = :t"
                ),
                {"i": template_id, "t": tenant_id},
            ).first()
            if source is None:
                dropped += 1
                continue
            copied = bind.execute(
                sa.text(
                    "INSERT INTO message_templates (tenant_id, name, channel, status, subject, "
                    "body_html, created_by) VALUES (:t, :n, 'email', 'active', :s, :b, :u) "
                    "RETURNING id"
                ),
                {"t": tenant_id, "n": source[0], "s": source[1], "b": source[2], "u": created_by},
            ).scalar_one()
            delay = int(step.get("delayDays") or 0) * 1440 + int(step.get("delayHours") or 0) * 60
            bind.execute(
                sa.text(
                    "INSERT INTO crm_sequence_steps (tenant_id, sequence_id, version, position, "
                    "kind, delay_minutes, template_id, config) "
                    "VALUES (:t, :s, 1, :p, 'email', :d, :m, :c)"
                ),
                {
                    "t": tenant_id,
                    "s": sequence_id,
                    "p": position,
                    "d": max(delay, 0),
                    "m": copied,
                    "c": json.dumps({"threaded": position > 0}),
                },
            )
            position += 1
    if dropped:
        print(f"0138: dropped {dropped} sequence step(s) whose email template no longer exists")
    op.drop_column("crm_sequences", "steps")
    op.drop_column("crm_sequences", "active")

    # --- Enrolments ------------------------------------------------------------------------
    for column in (
        sa.Column("sequence_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id")),
        sa.Column("crm_id", sa.BigInteger),
        sa.Column("stop_reason", sa.String(30)),
        sa.Column("pause_reason", sa.String(60)),
        sa.Column("source", sa.String(20), nullable=False, server_default="manual"),
        sa.Column("lead_stage", sa.String(30)),
        # The newest customer message at enrolment: anything after it is a reply. Message times
        # come from the provider (whole seconds, or the sender's own Date header), so ids decide.
        sa.Column("last_inbound_id", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column(
            "wait_activity_id",
            sa.BigInteger,
            sa.ForeignKey("crm_activities.id", ondelete="SET NULL"),
        ),
        sa.Column("last_step_at", sa.DateTime(timezone=True)),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ):
        op.add_column("crm_sequence_enrollments", column)
    op.execute(
        "UPDATE crm_sequence_enrollments e SET contact_id = l.contact_id, crm_id = l.crm_id, "
        "owner_id = l.owner_id, lead_stage = l.stage FROM leads l WHERE l.id = e.lead_id"
    )
    op.execute(
        "UPDATE crm_sequence_enrollments SET status = 'stopped', stop_reason = 'manual', "
        "stopped_at = completed_at WHERE status NOT IN " + ENROLLMENT_STATUS
    )
    op.alter_column("crm_sequence_enrollments", "contact_id", nullable=False)
    op.drop_constraint("uq_enrollment_tenant_seq_lead", "crm_sequence_enrollments", type_="unique")
    op.drop_index("ix_enrollment_worker", "crm_sequence_enrollments")
    op.create_check_constraint(
        "ck_crm_sequence_enrollments_status",
        "crm_sequence_enrollments",
        f"status IN {ENROLLMENT_STATUS}",
    )
    op.create_check_constraint(
        "ck_crm_sequence_enrollments_source",
        "crm_sequence_enrollments",
        "source IN ('manual', 'bulk', 'workflow', 'api')",
    )
    op.execute(
        "ALTER TABLE crm_sequence_enrollments ADD CONSTRAINT fk_crm_sequence_enrollments_contact "
        "FOREIGN KEY (tenant_id, contact_id) REFERENCES contacts (tenant_id, id)"
    )
    op.create_index(
        "uq_crm_sequence_enrollments_live",
        "crm_sequence_enrollments",
        ["tenant_id", "sequence_id", "contact_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('active', 'paused')"),
    )
    op.create_index(
        "ix_crm_sequence_enrollments_due",
        "crm_sequence_enrollments",
        ["next_step_at"],
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_crm_sequence_enrollments_contact",
        "crm_sequence_enrollments",
        ["tenant_id", "contact_id"],
    )
    op.create_index(
        "ix_crm_sequence_enrollments_sequence",
        "crm_sequence_enrollments",
        ["tenant_id", "sequence_id", "status"],
    )

    # --- Executions ------------------------------------------------------------------------
    for column in (
        sa.Column(
            "step_id",
            sa.BigInteger,
            sa.ForeignKey("crm_sequence_steps.id", ondelete="SET NULL"),
        ),
        sa.Column("kind", sa.String(20)),
        sa.Column(
            "message_id",
            sa.BigInteger,
            sa.ForeignKey("whatsapp_messages.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "activity_id",
            sa.BigInteger,
            sa.ForeignKey("crm_activities.id", ondelete="SET NULL"),
        ),
        sa.Column("scheduled_for", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(60)),
        sa.Column("error", sa.String(500)),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("replied_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ):
        op.add_column("crm_sequence_step_executions", column)
    op.execute(
        "UPDATE crm_sequence_step_executions SET status = 'skipped' WHERE status NOT IN "
        + EXECUTION_STATUS
    )
    op.alter_column("crm_sequence_step_executions", "status", server_default=None)
    op.create_check_constraint(
        "ck_crm_sequence_step_executions_status",
        "crm_sequence_step_executions",
        f"status IN {EXECUTION_STATUS}",
    )
    op.execute(
        "ALTER TABLE crm_sequence_step_executions "
        "DROP CONSTRAINT crm_sequence_step_executions_enrollment_id_fkey, "
        "ADD CONSTRAINT crm_sequence_step_executions_enrollment_id_fkey FOREIGN KEY "
        "(enrollment_id) REFERENCES crm_sequence_enrollments (id) ON DELETE CASCADE"
    )
    op.create_index(
        "ix_crm_sequence_step_executions_step", "crm_sequence_step_executions", ["step_id"]
    )
    op.create_index(
        "ix_crm_sequence_step_executions_message",
        "crm_sequence_step_executions",
        ["message_id"],
        postgresql_where=sa.text("message_id IS NOT NULL"),
    )

    # --- Security --------------------------------------------------------------------------
    op.execute("ALTER TABLE crm_sequence_steps ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_sequence_steps FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_access ON crm_sequence_steps USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_sequence_steps TO janus_app")
    _sequences("crm_sequence_steps", "grant", "janus_app")

    op.execute("GRANT SELECT, UPDATE ON crm_sequences TO janus_worker")
    op.execute("GRANT SELECT ON crm_sequence_steps TO janus_worker")
    op.execute("GRANT SELECT, UPDATE ON crm_sequence_enrollments TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE ON crm_sequence_step_executions TO janus_worker")
    _sequences("crm_sequence_step_executions", "grant", "janus_worker")
    op.execute("GRANT SELECT ON message_templates, template_parameters TO janus_worker")
    # Sends go out as the enrolment's owner: their name and email fill {{owner.*}}.
    op.execute("GRANT SELECT (id, name, email, phone) ON users TO janus_worker")

    op.execute(
        """CREATE FUNCTION public.claim_sequence_enrollment()
      RETURNS TABLE(id bigint, tenant_id bigint)
      LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT e.id, e.tenant_id FROM public.crm_sequence_enrollments e
      JOIN public.crm_sequences s ON s.id = e.sequence_id AND s.status = 'active'
      WHERE e.status = 'active' AND (
        (e.wait_activity_id IS NULL AND (e.next_step_at IS NULL OR e.next_step_at <= now()))
        OR (e.wait_activity_id IS NOT NULL AND NOT EXISTS (
          SELECT 1 FROM public.crm_activities a WHERE a.id = e.wait_activity_id
            AND a.completed_at IS NULL AND a.deleted_at IS NULL))
      )
      ORDER BY e.next_step_at NULLS FIRST, e.id
      LIMIT 1 FOR UPDATE OF e SKIP LOCKED
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.claim_sequence_enrollment() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.claim_sequence_enrollment() TO janus_worker")
    op.execute(
        """CREATE FUNCTION public.tenants_with_live_sequences()
      RETURNS SETOF bigint
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      SELECT DISTINCT e.tenant_id FROM public.crm_sequence_enrollments e
      WHERE e.status IN ('active', 'paused')
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.tenants_with_live_sequences() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.tenants_with_live_sequences() TO janus_worker")


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("DROP FUNCTION IF EXISTS public.tenants_with_live_sequences()")
    op.execute("DROP FUNCTION IF EXISTS public.claim_sequence_enrollment()")
    op.execute("REVOKE SELECT (id, name, email, phone) ON users FROM janus_worker")
    op.execute("REVOKE SELECT ON message_templates, template_parameters FROM janus_worker")
    _sequences("crm_sequence_step_executions", "revoke", "janus_worker")
    op.execute("REVOKE SELECT, INSERT, UPDATE ON crm_sequence_step_executions FROM janus_worker")
    op.execute("REVOKE SELECT, UPDATE ON crm_sequence_enrollments FROM janus_worker")
    op.execute("REVOKE SELECT, UPDATE ON crm_sequences FROM janus_worker")

    # Executions
    op.drop_index("ix_crm_sequence_step_executions_message", "crm_sequence_step_executions")
    op.drop_index("ix_crm_sequence_step_executions_step", "crm_sequence_step_executions")
    op.execute(
        "ALTER TABLE crm_sequence_step_executions "
        "DROP CONSTRAINT crm_sequence_step_executions_enrollment_id_fkey, "
        "ADD CONSTRAINT crm_sequence_step_executions_enrollment_id_fkey FOREIGN KEY "
        "(enrollment_id) REFERENCES crm_sequence_enrollments (id)"
    )
    op.drop_constraint(
        "ck_crm_sequence_step_executions_status", "crm_sequence_step_executions", type_="check"
    )
    op.alter_column("crm_sequence_step_executions", "status", server_default="pending")
    for name in (
        "created_at",
        "replied_at",
        "attempts",
        "error",
        "error_code",
        "scheduled_for",
        "activity_id",
        "message_id",
        "kind",
        "step_id",
    ):
        op.drop_column("crm_sequence_step_executions", name)

    # Enrolments
    op.drop_index("ix_crm_sequence_enrollments_sequence", "crm_sequence_enrollments")
    op.drop_index("ix_crm_sequence_enrollments_contact", "crm_sequence_enrollments")
    op.drop_index("ix_crm_sequence_enrollments_due", "crm_sequence_enrollments")
    op.drop_index("uq_crm_sequence_enrollments_live", "crm_sequence_enrollments")
    op.drop_constraint(
        "fk_crm_sequence_enrollments_contact", "crm_sequence_enrollments", type_="foreignkey"
    )
    op.drop_constraint(
        "ck_crm_sequence_enrollments_source", "crm_sequence_enrollments", type_="check"
    )
    op.drop_constraint(
        "ck_crm_sequence_enrollments_status", "crm_sequence_enrollments", type_="check"
    )
    op.execute(
        "UPDATE crm_sequence_enrollments SET status = 'cancelled' "
        "WHERE status IN ('stopped', 'paused')"
    )
    # The old table allowed one row per lead and sequence: keep the newest.
    op.execute(
        "DELETE FROM crm_sequence_enrollments e USING crm_sequence_enrollments n "
        "WHERE n.tenant_id = e.tenant_id AND n.sequence_id = e.sequence_id "
        "AND n.lead_id = e.lead_id AND n.id > e.id"
    )
    op.create_index(
        "ix_enrollment_worker",
        "crm_sequence_enrollments",
        ["tenant_id", "status", "next_step_at"],
    )
    op.create_unique_constraint(
        "uq_enrollment_tenant_seq_lead",
        "crm_sequence_enrollments",
        ["tenant_id", "sequence_id", "lead_id"],
    )
    op.alter_column("crm_sequence_enrollments", "contact_id", nullable=True)
    for name in (
        "updated_at",
        "stopped_at",
        "last_step_at",
        "wait_activity_id",
        "last_inbound_id",
        "lead_stage",
        "source",
        "pause_reason",
        "stop_reason",
        "crm_id",
        "owner_id",
        "sequence_version",
    ):
        op.drop_column("crm_sequence_enrollments", name)

    # Steps back into JSON (email steps only; the old format had no other kind).
    op.add_column(
        "crm_sequences",
        sa.Column("steps", sa.JSON, nullable=False, server_default=sa.text("'[]'::json")),
    )
    op.add_column(
        "crm_sequences", sa.Column("active", sa.Boolean, nullable=False, server_default="true")
    )
    rows = bind.execute(
        sa.text(
            "SELECT s.id, st.template_id, st.delay_minutes FROM crm_sequences s "
            "JOIN crm_sequence_steps st ON st.sequence_id = s.id AND st.version = s.version "
            "WHERE st.kind = 'email' ORDER BY s.id, st.position"
        )
    ).all()
    steps: dict[int, list[dict[str, object]]] = {}
    for sequence_id, template_id, delay in rows:
        steps.setdefault(sequence_id, []).append(
            {
                "templateId": str(template_id or ""),
                "delayDays": delay // 1440,
                "delayHours": (delay % 1440) // 60,
            }
        )
    for sequence_id, items in steps.items():
        bind.execute(
            sa.text("UPDATE crm_sequences SET steps = CAST(:s AS json) WHERE id = :i"),
            {"s": json.dumps(items), "i": sequence_id},
        )
    op.execute("UPDATE crm_sequences SET active = status IN ('active', 'draft', 'paused')")
    op.drop_table("crm_sequence_steps")
    op.drop_index("ix_crm_sequences_tenant_status", "crm_sequences")
    op.drop_constraint("ck_crm_sequences_visibility", "crm_sequences", type_="check")
    op.drop_constraint("ck_crm_sequences_status", "crm_sequences", type_="check")
    for name in (
        "archived_at",
        "version",
        "settings",
        "crm_id",
        "visibility",
        "owner_id",
        "status",
    ):
        op.drop_column("crm_sequences", name)
    op.execute("ALTER INDEX ix_crm_sequences_tenant_id RENAME TO ix_crm_email_sequences_tenant_id")
    op.rename_table("crm_sequences", "crm_email_sequences")
