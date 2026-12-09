"""Each Janus Intelligence question records the companies whose figures it was given

History and the follow-up memory sent to a model leave out a question that drew on a company the
session can no longer reach (auth/reach.py, removed access). Rows from before this record nothing,
so they take, failing closed, every company the person could read in the Portfolio and every
company their cited sources name (a company they have since left included); sandboxes are never
part of a Portfolio answer.
"""

from alembic import op

revision = "0564"
down_revision = "0563"


def upgrade() -> None:
    op.execute("ALTER TABLE portfolio_questions ADD COLUMN company_ids bigint[]")
    op.execute("""UPDATE portfolio_questions q SET company_ids = ARRAY(
        (SELECT m.tenant_id FROM memberships m JOIN roles r ON r.id = m.role_id
          WHERE m.user_id = q.user_id AND 'portfolio:read' = ANY(r.permissions)
         UNION
         SELECT t.id FROM tenants t
          WHERE lower(t.name) IN (
            SELECT lower(s ->> 'company') FROM jsonb_array_elements(q.sources) s))
        EXCEPT SELECT tenant_id FROM company_sandboxes
        ORDER BY 1)""")
    op.execute("ALTER TABLE portfolio_questions ALTER COLUMN company_ids SET NOT NULL")


def downgrade() -> None:
    op.execute("ALTER TABLE portfolio_questions DROP COLUMN company_ids")
