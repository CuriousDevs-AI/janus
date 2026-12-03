"""Support ticket numbers are unique per company

The screen made up a ticket's number from a hash (four digits), so two tickets could share one,
and the server kept whatever it was sent. The server now gives the number; the second and later
tickets that share a number are renumbered after the company's highest one, then the pair
(tenant_id, number) is made unique.
"""

from alembic import op

revision = "0531"
down_revision = "0530"


def upgrade() -> None:
    op.execute(
        r"""
        WITH dup AS (
            SELECT t.id, t.tenant_id,
                   row_number() OVER (PARTITION BY t.tenant_id ORDER BY t.id) AS n
            FROM support_tickets t
            WHERE EXISTS (
                SELECT 1 FROM support_tickets o
                WHERE o.tenant_id = t.tenant_id AND o.number = t.number AND o.id < t.id
            )
        ), top AS (
            SELECT tenant_id,
                   max(coalesce(nullif(regexp_replace(number, '\D', '', 'g'), '')::bigint, 0)) AS m
            FROM support_tickets GROUP BY tenant_id
        )
        UPDATE support_tickets s SET number = '#' || (top.m + dup.n)
        FROM dup JOIN top USING (tenant_id)
        WHERE s.id = dup.id
        """
    )
    op.create_unique_constraint(
        "uq_support_tickets_number", "support_tickets", ["tenant_id", "number"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_support_tickets_number", "support_tickets", type_="unique")
