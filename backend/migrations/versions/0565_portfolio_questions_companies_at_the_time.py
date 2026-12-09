"""Questions from before 0564 name only the companies that existed when they were asked

0564 gave each older question every company the person holds a Portfolio role in now, so a company
created later (a restored copy, a new subsidiary) hid questions that never drew on it. Those rows
take instead the companies the person could read in the Portfolio when the question was asked (a
`portfolio:read` membership of any status in a company that existed then; memberships are never
deleted, only disabled or archived) and the companies its cited sources name, sandboxes left out.

Rows 0564 filled are told apart by their transaction: its backfill and its ADD COLUMN ran in one, so
they share the `xmin` of the column's `pg_attribute` row. Rows the new `ask()` wrote keep what it
recorded. A row with nothing found for its time keeps 0564's value (fails closed).
"""

from alembic import op

revision = "0565"
down_revision = "0564"


def upgrade() -> None:
    op.execute("""UPDATE portfolio_questions q SET company_ids = asked.ids
      FROM (SELECT q2.id, ARRAY(
              (SELECT t.id FROM memberships m
                 JOIN roles r ON r.id = m.role_id
                 JOIN tenants t ON t.id = m.tenant_id
                WHERE m.user_id = q2.user_id AND 'portfolio:read' = ANY(r.permissions)
                  AND t.created_at <= q2.created_at
               UNION
               SELECT t.id FROM tenants t
                WHERE t.created_at <= q2.created_at
                  AND lower(t.name) IN (
                    SELECT lower(s ->> 'company') FROM jsonb_array_elements(q2.sources) s))
              EXCEPT SELECT tenant_id FROM company_sandboxes
              ORDER BY 1) AS ids
              FROM portfolio_questions q2
             WHERE q2.xmin = (SELECT a.xmin FROM pg_attribute a
                               WHERE a.attrelid = 'portfolio_questions'::regclass
                                 AND a.attname = 'company_ids')) asked
     WHERE q.id = asked.id AND cardinality(asked.ids) > 0""")


def downgrade() -> None:
    # The narrower companies stay: 0564's code reads them the same way.
    pass
