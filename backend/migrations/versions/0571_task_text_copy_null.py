"""A task without an Owner-hidden copy of its text holds SQL NULL

Tasks made with no such copy, and copies dropped or erased, were stored as the JSON value null
rather than as no value, so `owner_hidden_text IS NOT NULL` counted them. They become NULL, and
the column takes only a JSON object.
"""

from alembic import op

revision = "0571"
down_revision = "0570"


def upgrade() -> None:
    op.execute(
        "UPDATE crm_activities SET owner_hidden_text = NULL"
        " WHERE jsonb_typeof(owner_hidden_text) IS DISTINCT FROM 'object'"
        " AND owner_hidden_text IS NOT NULL"
    )
    op.execute(
        "ALTER TABLE crm_activities ADD CONSTRAINT ck_crm_activities_owner_hidden_text"
        " CHECK (jsonb_typeof(owner_hidden_text) = 'object')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE crm_activities DROP CONSTRAINT ck_crm_activities_owner_hidden_text")
