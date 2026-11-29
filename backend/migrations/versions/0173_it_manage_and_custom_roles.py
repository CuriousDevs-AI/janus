"""IT & Infrastructure gets its own permission, it:manage.

Until now IT access was settings:manage, so giving someone "IT" as extra access also let them
change every business setting, rename the company and read the audit trail. Now:

- Owners, admins and company admins (who hold everything) also hold it:manage.
- A member given settings:manage as extra access (the only way it could be given) gets it:manage
  instead; settings:manage is no longer something extra access can give.
- A company's own role that held settings:manage keeps IT by also holding it:manage.

Custom roles (roles.tenant_id set) already have row-level policies from 0002; nothing else is
needed for them.

Revision ID: 0173
Revises: 0151
"""

from alembic import op

revision: str = "0173"
down_revision: str = "0151"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE roles SET permissions = ARRAY(SELECT DISTINCT unnest("
        "permissions || ARRAY['it:manage']) ORDER BY 1) "
        "WHERE (tenant_id IS NULL AND name IN ('owner', 'admin', 'company_admin')) "
        "OR (tenant_id IS NOT NULL AND 'settings:manage' = ANY(permissions))"
    )
    op.execute(
        "UPDATE memberships SET extra_permissions = ARRAY(SELECT DISTINCT unnest("
        "array_replace(extra_permissions, 'settings:manage', 'it:manage')) ORDER BY 1) "
        "WHERE 'settings:manage' = ANY(extra_permissions)"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE memberships SET extra_permissions = ARRAY(SELECT DISTINCT unnest("
        "array_replace(extra_permissions, 'it:manage', 'settings:manage')) ORDER BY 1) "
        "WHERE 'it:manage' = ANY(extra_permissions)"
    )
    op.execute(
        "UPDATE roles SET permissions = array_remove(permissions, 'it:manage') "
        "WHERE 'it:manage' = ANY(permissions)"
    )
