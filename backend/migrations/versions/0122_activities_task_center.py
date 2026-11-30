"""Activities & Task Center — extend crm_activities for the unified task board.

Adds: assigned_to, created_by, completed_by, priority, all_day, remind_at,
reschedule_count, source, outcome_note, next_activity_id, deleted_at, crm_id,
location. Makes contact_id nullable (internal tasks). Fixes pagination indexes
and adds the composite index the new keyset cursor needs.

Data migration: for every lead with next_follow_up_on and no matching open
activity, inserts one (kind call, source follow_up, all_day, assigned to the
lead owner).

Revision ID: 0122
Revises: 0121
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0122"
down_revision: str = "0121"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # -- new columns --------------------------------------------------------
    op.add_column("crm_activities", sa.Column(
        "assigned_to", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True,
    ))
    op.add_column("crm_activities", sa.Column(
        "created_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True,
    ))
    op.add_column("crm_activities", sa.Column(
        "completed_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True,
    ))
    op.add_column("crm_activities", sa.Column(
        "priority", sa.String(10), server_default="normal", nullable=False,
    ))
    op.add_column("crm_activities", sa.Column(
        "all_day", sa.Boolean(), server_default=sa.text("false"), nullable=False,
    ))
    op.add_column("crm_activities", sa.Column(
        "remind_at", sa.DateTime(timezone=True), nullable=True,
    ))
    op.add_column("crm_activities", sa.Column(
        "reschedule_count", sa.Integer(), server_default="0", nullable=False,
    ))
    op.add_column("crm_activities", sa.Column(
        "source", sa.String(20), server_default="manual", nullable=False,
    ))
    op.add_column("crm_activities", sa.Column(
        "outcome_note", sa.Text(), server_default="", nullable=False,
    ))
    op.add_column("crm_activities", sa.Column(
        "next_activity_id", sa.BigInteger(), nullable=True,
    ))
    op.add_column("crm_activities", sa.Column(
        "deleted_at", sa.DateTime(timezone=True), nullable=True,
    ))
    op.add_column("crm_activities", sa.Column(
        "crm_id", sa.BigInteger(), nullable=True,
    ))
    op.add_column("crm_activities", sa.Column(
        "location", sa.String(500), server_default="", nullable=False,
    ))

    # -- backfill assigned_to and created_by from owner_id ------------------
    op.execute("UPDATE crm_activities SET assigned_to = owner_id WHERE assigned_to IS NULL")
    op.execute("UPDATE crm_activities SET created_by = owner_id WHERE created_by IS NULL")

    # -- backfill crm_id from the lead when present -------------------------
    op.execute("""
        UPDATE crm_activities a
        SET crm_id = l.crm_id
        FROM leads l
        WHERE a.lead_id = l.id AND a.tenant_id = l.tenant_id AND a.crm_id IS NULL AND l.crm_id IS NOT NULL
    """)

    # -- make contact_id nullable (internal tasks) --------------------------
    op.alter_column("crm_activities", "contact_id", nullable=True)

    # -- drop the old kind CHECK and add the updated one --------------------
    op.drop_constraint("ck_crm_activities_kind", "crm_activities")
    op.create_check_constraint(
        "ck_crm_activities_kind", "crm_activities",
        "kind IN ('call', 'meeting', 'email', 'task', 'note')",
    )

    # -- add priority CHECK -------------------------------------------------
    op.create_check_constraint(
        "ck_crm_activities_priority", "crm_activities",
        "priority IN ('low', 'normal', 'high')",
    )

    # -- add source CHECK ---------------------------------------------------
    op.create_check_constraint(
        "ck_crm_activities_source", "crm_activities",
        "source IN ('manual', 'follow_up', 'sequence', 'automation', 'ai')",
    )

    # -- indexes for keyset pagination and scoping --------------------------
    op.create_index(
        "ix_crm_activities_tenant_assigned_open",
        "crm_activities",
        ["tenant_id", "assigned_to", "completed_at", "due_at"],
    )
    op.create_index(
        "ix_crm_activities_tenant_due",
        "crm_activities",
        ["tenant_id", "due_at"],
    )
    op.create_index(
        "ix_crm_activities_deleted",
        "crm_activities",
        ["deleted_at"],
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )

    # -- self-FK for next_activity_id ---------------------------------------
    op.create_foreign_key(
        "fk_crm_activities_next", "crm_activities",
        "crm_activities", ["next_activity_id"], ["id"],
        ondelete="SET NULL",
    )

    # -- data migration: lead follow-ups → activities -----------------------
    op.execute("""
        INSERT INTO crm_activities (
            tenant_id, kind, subject, description,
            lead_id, contact_id, owner_id, assigned_to, created_by,
            due_at, all_day, source, crm_id, priority,
            reschedule_count, outcome_note, location
        )
        SELECT
            l.tenant_id,
            'call',
            'Follow up with ' || COALESCE(NULLIF(c.name, ''), c.phone_e164, 'lead'),
            '',
            l.id,
            l.contact_id,
            l.owner_id,
            l.owner_id,
            l.owner_id,
            l.next_follow_up_on::timestamp AT TIME ZONE 'Asia/Kolkata' + INTERVAL '10 hours',
            true,
            'follow_up',
            l.crm_id,
            'normal',
            0, '', ''
        FROM leads l
        JOIN contacts c ON c.id = l.contact_id AND c.tenant_id = l.tenant_id
        WHERE l.next_follow_up_on IS NOT NULL
          AND l.stage NOT IN ('won', 'lost')
          AND NOT EXISTS (
              SELECT 1 FROM crm_activities a
              WHERE a.lead_id = l.id
                AND a.tenant_id = l.tenant_id
                AND a.completed_at IS NULL
                AND a.deleted_at IS NULL
                AND a.due_at::date = l.next_follow_up_on
          )
    """)


def downgrade() -> None:
    op.drop_constraint("fk_crm_activities_next", "crm_activities")
    op.drop_index("ix_crm_activities_deleted")
    op.drop_index("ix_crm_activities_tenant_due")
    op.drop_index("ix_crm_activities_tenant_assigned_open")
    op.drop_constraint("ck_crm_activities_source", "crm_activities")
    op.drop_constraint("ck_crm_activities_priority", "crm_activities")
    op.drop_constraint("ck_crm_activities_kind", "crm_activities")
    op.create_check_constraint(
        "ck_crm_activities_kind", "crm_activities",
        "kind IN ('call', 'meeting', 'email', 'task', 'note')",
    )
    op.alter_column("crm_activities", "contact_id", nullable=False)
    op.drop_column("crm_activities", "location")
    op.drop_column("crm_activities", "crm_id")
    op.drop_column("crm_activities", "deleted_at")
    op.drop_column("crm_activities", "next_activity_id")
    op.drop_column("crm_activities", "outcome_note")
    op.drop_column("crm_activities", "source")
    op.drop_column("crm_activities", "reschedule_count")
    op.drop_column("crm_activities", "remind_at")
    op.drop_column("crm_activities", "all_day")
    op.drop_column("crm_activities", "priority")
    op.drop_column("crm_activities", "completed_by")
    op.drop_column("crm_activities", "created_by")
    op.drop_column("crm_activities", "assigned_to")
