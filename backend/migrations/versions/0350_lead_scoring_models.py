"""Lead scoring an admin can set: rules per CRM, versioned, and a model learned from won and lost.

- crm_scoring_versions: every saved set of scoring rules, never edited (the history is the audit
  trail of what scored leads when). crm_key 0 is the company's model; a CRM workspace's id is
  that CRM's own model. `inherits` marks a CRM going back to the company model. Each version also
  says how the score is made (rules, learned or a blend, with the learned share) and the Hot and
  Warm thresholds.
- crm_scoring_learned: per company and crm_key, the model fitted on its own won and lost leads of
  the last 12 months (or "not enough history yet" with the counts), its accuracy on held-out
  leads, and when it was trained. requested_at marks "retrain now".
- crm_lead_scores gains the grade, the top reasons, how it was made and with which version, and
  the rules and learned parts of a blend; indexes for sorting and filtering lists by score.
- scoring_retrain_due(n): the worker's weekly retrain list across companies (SECURITY DEFINER,
  like claim_crm_jobs): models never trained, a week old, or asked for.
- The worker may read the new tables and custom field values (rules can score them), write
  learned models, and ask for leads to be rescored after retraining (INSERT on crm_jobs).

Revision ID: 0350
Revises: 0320
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0350"
down_revision: str = "0320"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TABLES = ("crm_scoring_versions", "crm_scoring_learned")


def upgrade() -> None:
    op.create_table(
        "crm_scoring_versions",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("crm_key", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("inherits", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("mode", sa.String(10), nullable=False, server_default="rules"),
        sa.Column("blend_learned", sa.SmallInteger, nullable=False, server_default="50"),
        sa.Column("hot_at", sa.SmallInteger, nullable=False, server_default="70"),
        sa.Column("warm_at", sa.SmallInteger, nullable=False, server_default="40"),
        sa.Column("rules", JSONB, nullable=False, server_default="{}"),
        sa.Column("note", sa.String(300), nullable=False, server_default=""),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("mode IN ('rules', 'learned', 'blend')", name="ck_crm_scoring_mode"),
        sa.CheckConstraint("blend_learned BETWEEN 0 AND 100", name="ck_crm_scoring_blend"),
        sa.CheckConstraint(
            "warm_at BETWEEN 1 AND 99 AND hot_at BETWEEN 2 AND 100 AND warm_at < hot_at",
            name="ck_crm_scoring_bands",
        ),
        sa.UniqueConstraint(
            "tenant_id", "crm_key", "version", name="uq_crm_scoring_versions_version"
        ),
    )
    op.create_table(
        "crm_scoring_learned",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("crm_key", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("status", sa.String(20), nullable=False, server_default="waiting"),
        sa.Column("won", sa.Integer, nullable=False, server_default="0"),
        sa.Column("lost", sa.Integer, nullable=False, server_default="0"),
        sa.Column("model", JSONB, nullable=False, server_default="{}"),
        sa.Column("metrics", JSONB, nullable=False, server_default="{}"),
        sa.Column("trained_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('waiting', 'ready', 'not_enough', 'failed')",
            name="ck_crm_scoring_learned_status",
        ),
        sa.UniqueConstraint("tenant_id", "crm_key", name="uq_crm_scoring_learned_key"),
    )
    for table in NEW_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )

    op.add_column("crm_lead_scores", sa.Column("grade", sa.String(8), nullable=True))
    op.add_column(
        "crm_lead_scores", sa.Column("reasons", JSONB, nullable=False, server_default="[]")
    )
    op.add_column(
        "crm_lead_scores",
        sa.Column("method", sa.String(10), nullable=False, server_default="rules"),
    )
    op.add_column(
        "crm_lead_scores",
        sa.Column("model_version", sa.Integer, nullable=False, server_default="0"),
    )
    op.add_column("crm_lead_scores", sa.Column("rules_score", sa.Integer, nullable=True))
    op.add_column("crm_lead_scores", sa.Column("learned_score", sa.Integer, nullable=True))
    op.create_index("ix_crm_lead_scores_tenant_score", "crm_lead_scores", ["tenant_id", "score"])
    op.create_index("ix_crm_lead_scores_tenant_grade", "crm_lead_scores", ["tenant_id", "grade"])

    op.execute("GRANT SELECT, INSERT ON crm_scoring_versions TO janus_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON crm_scoring_learned TO janus_app")
    op.execute("GRANT SELECT ON crm_scoring_versions TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE ON crm_scoring_learned TO janus_worker")
    op.execute("GRANT SELECT ON crm_custom_field_defs, crm_custom_field_vals TO janus_worker")
    # After retraining, the worker asks for the model's open leads to be rescored.
    op.execute("GRANT INSERT ON crm_jobs TO janus_worker")

    op.execute(
        """CREATE FUNCTION public.scoring_retrain_due(max_rows integer)
      RETURNS TABLE(tenant_id bigint, crm_key bigint)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$
      WITH latest AS (
        SELECT DISTINCT ON (v.tenant_id, v.crm_key) v.tenant_id, v.crm_key, v.inherits
          FROM public.crm_scoring_versions v
         WHERE v.crm_key <> 0
         ORDER BY v.tenant_id, v.crm_key, v.version DESC
      ), keys AS (
        SELECT t.id AS tenant_id, 0::bigint AS crm_key FROM public.tenants t
        UNION ALL
        SELECT l.tenant_id, l.crm_key FROM latest l WHERE NOT l.inherits
      )
      SELECT k.tenant_id, k.crm_key
        FROM keys k
        LEFT JOIN public.crm_scoring_learned m
          ON m.tenant_id = k.tenant_id AND m.crm_key = k.crm_key
       WHERE m.id IS NULL OR m.requested_at IS NOT NULL
          OR m.trained_at IS NULL OR m.trained_at < now() - interval '7 days'
       ORDER BY m.requested_at NULLS LAST, m.trained_at NULLS FIRST, k.tenant_id, k.crm_key
       LIMIT max_rows
    $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.scoring_retrain_due(integer) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.scoring_retrain_due(integer) TO janus_worker")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.scoring_retrain_due(integer)")
    op.execute("REVOKE INSERT ON crm_jobs FROM janus_worker")
    op.execute("REVOKE SELECT ON crm_custom_field_defs, crm_custom_field_vals FROM janus_worker")
    op.drop_index("ix_crm_lead_scores_tenant_grade", table_name="crm_lead_scores")
    op.drop_index("ix_crm_lead_scores_tenant_score", table_name="crm_lead_scores")
    for column in ("learned_score", "rules_score", "model_version", "method", "reasons", "grade"):
        op.drop_column("crm_lead_scores", column)
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
