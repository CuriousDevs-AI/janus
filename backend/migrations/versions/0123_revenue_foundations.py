"""Revenue foundations: deal lifecycle, reporting lines, goals, deal history.

Adds to deals: owner_id, won_at, closed_at, deal_type, forecast_category,
forecast_category_locked, next_step.

Adds to memberships: manager_id.
Adds to teams: parent_id, lead_id.

Creates: crm_deal_history, goals.

Backfills deal.owner_id from lead.owner_id.
Backfills deal.won_at from lost_at (for lost) or updated_at (for won).

Adds goals:manage, forecast:submit, forecast:adjust, forecast:read_all to
owner, admin, manager and agent roles.

Revision ID: 0123
Revises: 0122
"""

from alembic import op
import sqlalchemy as sa


revision = "0123"
down_revision = "0122"


def upgrade() -> None:
    # -- Deal lifecycle columns --
    op.add_column("deals", sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True))
    op.add_column("deals", sa.Column("won_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("deals", sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("deals", sa.Column("deal_type", sa.String(20), server_default="new", nullable=False))
    op.add_column("deals", sa.Column("forecast_category", sa.String(20), server_default="pipeline", nullable=False))
    op.add_column("deals", sa.Column("forecast_category_locked", sa.Boolean(), server_default="false", nullable=False))
    op.add_column("deals", sa.Column("next_step", sa.String(500), nullable=True))

    # Backfill owner_id from lead.owner_id
    op.execute("""
        UPDATE deals d
        SET owner_id = l.owner_id
        FROM leads l
        WHERE l.tenant_id = d.tenant_id AND l.id = d.lead_id AND d.owner_id IS NULL
    """)

    # Backfill won_at for won deals, closed_at for won and lost
    op.execute("""
        UPDATE deals SET won_at = updated_at, closed_at = updated_at
        WHERE stage = 'won' AND won_at IS NULL
    """)
    op.execute("""
        UPDATE deals SET closed_at = COALESCE(lost_at, updated_at)
        WHERE stage = 'lost' AND closed_at IS NULL
    """)

    # Backfill forecast_category from stage
    op.execute("""
        UPDATE deals SET forecast_category = CASE
            WHEN stage = 'won' THEN 'closed'
            WHEN stage = 'lost' THEN 'omitted'
            WHEN stage IN ('negotiation', 'approval') THEN 'commit'
            WHEN stage IN ('proposal') THEN 'best_case'
            ELSE 'pipeline'
        END
    """)

    op.create_index("ix_deals_owner_id", "deals", ["tenant_id", "owner_id"])
    op.create_index("ix_deals_won_at", "deals", ["tenant_id", "won_at"])

    # -- Deal history --
    op.create_table(
        "crm_deal_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger(), nullable=False, index=True),
        sa.Column("deal_id", sa.BigInteger(), nullable=False),
        sa.Column("field", sa.String(30), nullable=False),
        sa.Column("old_value", sa.String(500), nullable=True),
        sa.Column("new_value", sa.String(500), nullable=True),
        sa.Column("changed_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "deal_id"],
            ["deals.tenant_id", "deals.id"],
            ondelete="CASCADE",
            name="fk_deal_history_deal",
        ),
    )
    op.create_index("ix_deal_history_tenant_deal", "crm_deal_history", ["tenant_id", "deal_id"])

    # RLS
    op.execute("ALTER TABLE crm_deal_history ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_deal_history FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_access ON crm_deal_history
        USING (tenant_id = current_setting('app.tenant_id')::bigint)
    """)
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_deal_history TO janus_app")

    # -- Reporting lines --
    op.execute("ALTER TABLE memberships ADD COLUMN IF NOT EXISTS manager_id BIGINT REFERENCES memberships(id)")

    op.add_column("teams", sa.Column("parent_id", sa.BigInteger(), sa.ForeignKey("teams.id"), nullable=True))
    op.add_column("teams", sa.Column("lead_id", sa.BigInteger(), sa.ForeignKey("memberships.id"), nullable=True))

    # Backfill manager_id from HR employee managerId (linked by email)
    op.execute("""
        UPDATE memberships m
        SET manager_id = mgr_m.id
        FROM hr_records emp
        JOIN users emp_u ON lower(emp_u.email) = lower(emp.key)
        JOIN hr_records mgr ON mgr.tenant_id = emp.tenant_id
            AND mgr.kind = 'employee'
            AND mgr.key = emp.data->>'managerId'
        JOIN users mgr_u ON lower(mgr_u.email) = lower(mgr.key)
        JOIN memberships mgr_m ON mgr_m.tenant_id = emp.tenant_id AND mgr_m.user_id = mgr_u.id
        WHERE emp.kind = 'employee'
            AND emp.data->>'managerId' IS NOT NULL
            AND emp.data->>'managerId' != ''
            AND m.tenant_id = emp.tenant_id
            AND m.user_id = emp_u.id
            AND m.manager_id IS NULL
    """)

    # -- Goals --
    op.create_table(
        "goals",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger(), sa.ForeignKey("tenants.id"), nullable=False, index=True),
        sa.Column("metric", sa.String(30), nullable=False),
        sa.Column("subject_kind", sa.String(20), nullable=False),
        sa.Column("subject_id", sa.BigInteger(), nullable=True),
        sa.Column("period_key", sa.String(20), nullable=False),
        sa.Column("amount", sa.Numeric(16, 2), nullable=False),
        sa.Column("allocation", sa.String(20), server_default="manual", nullable=False),
        sa.Column("set_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "metric", "subject_kind", "subject_id", "period_key",
            name="uq_goal_subject_period",
        ),
        sa.CheckConstraint(
            "subject_kind IN ('company', 'workspace', 'team', 'person')",
            name="ck_goal_subject_kind",
        ),
        sa.CheckConstraint("amount >= 0", name="ck_goal_amount_nonneg"),
    )
    op.create_index("ix_goals_tenant_period", "goals", ["tenant_id", "period_key"])
    op.create_index("ix_goals_tenant_subject", "goals", ["tenant_id", "subject_kind", "subject_id"])

    # RLS
    op.execute("ALTER TABLE goals ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE goals FORCE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY tenant_access ON goals
        USING (tenant_id = current_setting('app.tenant_id')::bigint)
    """)
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON goals TO janus_app")

    # Migrate crm_sales_targets into goals
    op.execute("""
        INSERT INTO goals (tenant_id, metric, subject_kind, subject_id, period_key, amount, allocation, set_by, created_at, updated_at)
        SELECT
            t.tenant_id,
            'bookings',
            CASE WHEN t.owner_id IS NULL THEN 'company' ELSE 'person' END,
            t.owner_id,
            t.period,
            t.target_amount,
            'manual',
            COALESCE(
                (SELECT m.user_id FROM memberships m WHERE m.tenant_id = t.tenant_id LIMIT 1),
                1
            ),
            t.created_at,
            t.updated_at
        FROM crm_sales_targets t
        ON CONFLICT (tenant_id, metric, subject_kind, subject_id, period_key) DO NOTHING
    """)

    # Migrate portfolio_targets into goals
    op.execute("""
        INSERT INTO goals (tenant_id, metric, subject_kind, subject_id, period_key, amount, allocation, set_by, created_at, updated_at)
        SELECT
            pt.tenant_id,
            pt.metric,
            'company',
            NULL,
            'monthly',
            pt.monthly,
            'manual',
            COALESCE(pt.updated_by, 1),
            pt.updated_at,
            pt.updated_at
        FROM portfolio_targets pt
        ON CONFLICT (tenant_id, metric, subject_kind, subject_id, period_key) DO NOTHING
    """)

    # -- Permissions --
    new_perms = ["goals:manage", "forecast:submit", "forecast:adjust", "forecast:read_all"]
    for perm in new_perms:
        # Add to owner and admin roles
        op.execute(f"""
            UPDATE roles SET permissions = array_append(permissions, '{perm}')
            WHERE name IN ('owner', 'admin', 'company_admin')
            AND NOT ('{perm}' = ANY(permissions))
        """)
    # Manager gets all four
    for perm in new_perms:
        op.execute(f"""
            UPDATE roles SET permissions = array_append(permissions, '{perm}')
            WHERE name = 'manager'
            AND NOT ('{perm}' = ANY(permissions))
        """)
    # Agent gets forecast:submit
    op.execute("""
        UPDATE roles SET permissions = array_append(permissions, 'forecast:submit')
        WHERE name = 'agent'
        AND NOT ('forecast:submit' = ANY(permissions))
    """)


def downgrade() -> None:
    op.execute("DELETE FROM goals WHERE metric IN (SELECT DISTINCT metric FROM portfolio_targets)")
    op.execute("DELETE FROM goals")
    op.drop_table("goals")

    op.drop_table("crm_deal_history")

    op.drop_column("teams", "lead_id")
    op.drop_column("teams", "parent_id")
    op.drop_column("memberships", "manager_id")

    op.drop_index("ix_deals_won_at", "deals")
    op.drop_index("ix_deals_owner_id", "deals")
    op.drop_column("deals", "next_step")
    op.drop_column("deals", "forecast_category_locked")
    op.drop_column("deals", "forecast_category")
    op.drop_column("deals", "deal_type")
    op.drop_column("deals", "closed_at")
    op.drop_column("deals", "won_at")
    op.drop_column("deals", "owner_id")

    # Remove permissions
    for perm in ["goals:manage", "forecast:submit", "forecast:adjust", "forecast:read_all"]:
        op.execute(f"UPDATE roles SET permissions = array_remove(permissions, '{perm}')")
