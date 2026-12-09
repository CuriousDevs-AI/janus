"""A lead, booking page or web form is filed in a CRM workspace of its own company, and a team's
parent and lead are its own company's team and member

These links had single-column foreign keys, which accept another company's id. Each now
references (tenant_id, id), so the database refuses a cross-company link whatever path writes it.
crm_workspaces gets the (tenant_id, id) key memberships and teams already have (0003).
"""

from alembic import op

revision = "0560"
down_revision = "0546"

# (table, column, old constraint, new constraint, referenced table)
LINKS = (
    ("leads", "crm_id", "fk_leads_crm", "fk_leads_crm_same_tenant", "crm_workspaces"),
    (
        "booking_pages",
        "crm_id",
        "booking_pages_crm_id_fkey",
        "fk_booking_pages_crm_same_tenant",
        "crm_workspaces",
    ),
    (
        "crm_web_forms",
        "crm_id",
        "fk_web_forms_crm",
        "fk_web_forms_crm_same_tenant",
        "crm_workspaces",
    ),
    ("teams", "parent_id", "teams_parent_id_fkey", "fk_teams_parent_same_tenant", "teams"),
    ("teams", "lead_id", "teams_lead_id_fkey", "fk_teams_lead_same_tenant", "memberships"),
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE crm_workspaces "
        "ADD CONSTRAINT uq_crm_workspaces_tenant_id UNIQUE (tenant_id, id)"
    )
    for table, column, old, new, target in LINKS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {old}")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {new} FOREIGN KEY (tenant_id, {column}) "
            f"REFERENCES {target} (tenant_id, id)"
        )


def downgrade() -> None:
    for table, column, old, new, target in LINKS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {new}")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {old} FOREIGN KEY ({column}) "
            f"REFERENCES {target} (id)"
        )
    op.execute("ALTER TABLE crm_workspaces DROP CONSTRAINT uq_crm_workspaces_tenant_id")
