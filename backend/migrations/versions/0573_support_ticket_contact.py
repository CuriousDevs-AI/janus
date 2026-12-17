"""A support ticket names the customer it was opened for, so an erasure can find it

A ticket kept only a free-text copy of the customer's name (0536), so erasing that customer
(privacy/service.erase) could not tell which tickets were theirs and left the name on them, shown
and searchable. A ticket now keeps the customer's id, scoped to its company like every other
customer link. Tickets on file are linked where their customer text is exactly one current
customer's name, email or phone in the same company; a text that fits two customers, or none,
stays unlinked (erasure still clears an unlinked ticket whose text is the erased person's).
"""

from alembic import op

revision = "0573"
down_revision = "0572"


def upgrade() -> None:
    op.execute("ALTER TABLE support_tickets ADD COLUMN contact_id bigint")
    op.execute(
        "ALTER TABLE support_tickets ADD CONSTRAINT fk_support_tickets_contact"
        " FOREIGN KEY (tenant_id, contact_id) REFERENCES contacts (tenant_id, id)"
    )
    op.execute(
        "CREATE INDEX ix_support_tickets_tenant_contact ON support_tickets (tenant_id, contact_id)"
        " WHERE contact_id IS NOT NULL"
    )
    # The ticket's text against each current customer's name, email and phone, as one row per
    # value; a text that fits more than one customer is left alone.
    op.execute(
        """
        WITH said AS (
            SELECT tenant_id, id, lower(btrim(value)) AS text
            FROM contacts, LATERAL unnest(ARRAY[name, email, phone_e164]) AS value
            WHERE erased_at IS NULL AND archived_at IS NULL AND btrim(coalesce(value, '')) <> ''
        ), only_one AS (
            SELECT tenant_id, text, min(id) AS id FROM said
            GROUP BY tenant_id, text HAVING count(DISTINCT id) = 1
        )
        UPDATE support_tickets t SET contact_id = o.id
        FROM only_one o
        WHERE t.contact_id IS NULL AND o.tenant_id = t.tenant_id
          AND o.text = lower(btrim(t.customer))
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX ix_support_tickets_tenant_contact")
    op.execute("ALTER TABLE support_tickets DROP CONSTRAINT fk_support_tickets_contact")
    op.execute("ALTER TABLE support_tickets DROP COLUMN contact_id")
