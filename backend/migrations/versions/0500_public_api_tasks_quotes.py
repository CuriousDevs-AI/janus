"""The public REST API reaches tasks and quotes.

- developer_keys.scopes may also hold tasks:read, tasks:write, quotes:read and quotes:write.
- developer_idempotency: what a key's write answered the first time, per Idempotency-Key, so a
  retry of a task, a quote or a send gets the same answer instead of doing it twice. Rows older
  than a day are cleared as the key makes new ones.

Revision ID: 0500
Revises: 0490
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0500"
down_revision: str = "0490"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_SCOPES = (
    "leads:read",
    "leads:write",
    "deals:read",
    "deals:write",
    "customers:read",
    "customers:write",
)
NEW_SCOPES = (*OLD_SCOPES, "tasks:read", "tasks:write", "quotes:read", "quotes:write")


def _scopes(scopes: tuple[str, ...]) -> None:
    allowed = ", ".join(f"'{scope}'" for scope in scopes)
    op.drop_constraint("ck_developer_key_scopes", "developer_keys", type_="check")
    op.create_check_constraint(
        "ck_developer_key_scopes",
        "developer_keys",
        f"cardinality(scopes) > 0 AND scopes <@ ARRAY[{allowed}]::varchar[]",
    )


def upgrade() -> None:
    _scopes(NEW_SCOPES)
    op.create_table(
        "developer_idempotency",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger,
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "key_id",
            sa.BigInteger,
            sa.ForeignKey("developer_keys.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("idempotency_key", sa.String(80), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.SmallInteger),
        sa.Column("response", JSONB),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "key_id", "action", "idempotency_key", name="uq_developer_idempotency_key"
        ),
    )
    op.create_index(
        "ix_developer_idempotency_age", "developer_idempotency", ["key_id", "created_at"]
    )
    op.execute("ALTER TABLE developer_idempotency ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE developer_idempotency FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_only ON developer_idempotency FOR ALL "
        "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON developer_idempotency TO janus_app")


def downgrade() -> None:
    op.execute("REVOKE ALL ON developer_idempotency FROM janus_app")
    op.drop_table("developer_idempotency")
    old = "ARRAY[" + ", ".join(f"'{scope}'" for scope in OLD_SCOPES) + "]::varchar[]"
    kept = f"ARRAY(SELECT s FROM unnest(scopes) s WHERE s = ANY({old}))::varchar[]"
    # A key that only had the new scopes could do nothing any more: it goes.
    op.execute(f"DELETE FROM developer_keys WHERE cardinality({kept}) = 0")
    op.execute(f"UPDATE developer_keys SET scopes = {kept} WHERE NOT (scopes <@ {old})")
    _scopes(OLD_SCOPES)
