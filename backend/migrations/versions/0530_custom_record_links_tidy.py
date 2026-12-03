"""Custom records keep their links whole.

crm_custom_records.attention  why a record needs someone to look at it, e.g. "The lead linked in
                              Lead was deleted. Pick another one." Set when a required lookup's
                              target is deleted or erased; cleared when the record is next saved.

One-time data step: links in crm_custom_record_links whose lead, deal, customer or custom record
no longer exists (deleted before the app cleared links itself) are removed, the value is taken
out of the record, and a record whose lookup was required is marked as needing attention. The
count is printed and written to each affected company's audit log.

No new table and no new grants: janus_app already reads and writes crm_custom_records.

Revision ID: 0530
Revises: 0510
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0530"
down_revision: str = "0510"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Links whose target is gone. Each kind is checked against its own table in the same company.
DANGLING = """
    SELECT l.id, l.tenant_id, l.record_id, l.field_key, l.target_type
    FROM crm_custom_record_links l
    WHERE (l.target_type = 'lead' AND NOT EXISTS (
              SELECT 1 FROM leads t WHERE t.tenant_id = l.tenant_id AND t.id = l.target_id))
       OR (l.target_type = 'deal' AND NOT EXISTS (
              SELECT 1 FROM deals t WHERE t.tenant_id = l.tenant_id AND t.id = l.target_id))
       OR (l.target_type = 'customer' AND NOT EXISTS (
              SELECT 1 FROM contacts t WHERE t.tenant_id = l.tenant_id AND t.id = l.target_id))
       OR (l.target_type = 'record' AND NOT EXISTS (
              SELECT 1 FROM crm_custom_records t
              WHERE t.tenant_id = l.tenant_id AND t.id = l.target_id))
"""


def upgrade() -> None:
    op.add_column("crm_custom_records", sa.Column("attention", sa.String(300), nullable=True))
    total = clean(op.get_bind())
    print(f"0530: removed {total} custom record link(s) to deleted records")


def clean(bind: sa.Connection) -> int:
    """Removes links to records that no longer exist; returns how many (tests call it too)."""
    # Each record's dangling lookups go out of its values together; required ones leave a note
    # instead of a failure.
    bind.execute(
        sa.text(
            f"""
            WITH d AS ({DANGLING}),
            info AS (
                SELECT d.tenant_id, d.record_id, d.field_key, d.target_type,
                       f->>'label' AS label,
                       COALESCE((f->>'required')::boolean, false) AS required
                FROM d
                JOIN crm_custom_records r ON r.tenant_id = d.tenant_id AND r.id = d.record_id
                JOIN crm_custom_objects o ON o.tenant_id = r.tenant_id AND o.id = r.object_id
                LEFT JOIN LATERAL jsonb_array_elements(o.fields) f ON f->>'key' = d.field_key
            ),
            agg AS (
                SELECT tenant_id, record_id,
                       array_agg(field_key) AS keys,
                       string_agg(COALESCE(label, field_key), ', ') FILTER (WHERE required) AS req,
                       min(target_type) FILTER (WHERE required) AS kind
                FROM info
                GROUP BY tenant_id, record_id
            )
            UPDATE crm_custom_records r
            SET "values" = r."values" - agg.keys,
                attention = CASE WHEN agg.req IS NULL THEN r.attention
                    ELSE left('The ' || agg.kind || ' linked in ' || agg.req
                              || ' was deleted. Pick another one.', 300) END
            FROM agg
            WHERE r.tenant_id = agg.tenant_id AND r.id = agg.record_id
            """
        )
    )
    counts = bind.execute(
        sa.text(f"SELECT tenant_id, count(*) FROM ({DANGLING}) d GROUP BY tenant_id")
    ).all()
    bind.execute(
        sa.text(f"DELETE FROM crm_custom_record_links WHERE id IN (SELECT id FROM ({DANGLING}) d)")
    )
    for tenant_id, count in counts:
        bind.execute(
            sa.text(
                "INSERT INTO audit_log (tenant_id, action, details) VALUES "
                "(:t, 'crm.custom_record.links_cleaned', "
                "jsonb_build_object('links', CAST(:n AS integer), 'by', 'migration 0530'))"
            ),
            {"t": tenant_id, "n": int(count)},
        )
    return sum(int(n) for _, n in counts)


def downgrade() -> None:
    # Removed links pointed at nothing, so there is nothing to put back.
    op.drop_column("crm_custom_records", "attention")
