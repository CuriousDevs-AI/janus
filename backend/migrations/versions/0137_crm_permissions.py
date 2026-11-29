"""CRM finish: the permissions the Sequences, Quotes, Knowledge and Automations work needs.

- sequences:manage: build and change sequences (reps may still enrol their own leads).
- quotes:approve: approve a quote whose discount is above the company's limit.
- knowledge:manage: add, change and remove knowledge sources (everyone with CRM may search).
- automations:manage for sales managers, who run the CRM's workflows.

Owners and admins (and company admins) hold everything; managers get the three CRM ones.

Revision ID: 0137
Revises: 0136
"""

from alembic import op

revision: str = "0137"
down_revision: str = "0136"
branch_labels = None
depends_on = None

GRANTS = {
    "sequences:manage": ("owner", "admin", "company_admin", "manager"),
    "quotes:approve": ("owner", "admin", "company_admin", "manager"),
    "knowledge:manage": ("owner", "admin", "company_admin"),
    "automations:manage": ("manager",),
}


def upgrade() -> None:
    for permission, roles in GRANTS.items():
        names = ", ".join(f"'{r}'" for r in roles)
        op.execute(
            "UPDATE roles SET permissions = ARRAY(SELECT DISTINCT unnest("
            f"permissions || ARRAY['{permission}']) ORDER BY 1) "
            f"WHERE tenant_id IS NULL AND name IN ({names})"
        )


def downgrade() -> None:
    for permission in ("sequences:manage", "quotes:approve", "knowledge:manage"):
        op.execute(
            f"UPDATE roles SET permissions = array_remove(permissions, '{permission}') "
            f"WHERE '{permission}' = ANY(permissions)"
        )
    op.execute(
        "UPDATE roles SET permissions = array_remove(permissions, 'automations:manage') "
        "WHERE tenant_id IS NULL AND name = 'manager'"
    )
