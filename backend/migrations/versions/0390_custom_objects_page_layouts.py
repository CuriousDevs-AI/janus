"""Custom objects (a company's own record types) and page layouts.

- crm_custom_objects: a record type an admin defines ("Site visit", "Machine", "Shipment"): its
  key, names, icon, fields (JSONB list), primary display field and per-role access
  ({role name: ["view", "create", "edit", "delete"]}). Never hard-deleted: `active` goes false.
- crm_custom_records: one generic table for every object's records. `values` is JSONB checked by
  the API against the object's fields; `title` is the primary field's text, kept for search and
  sorting. A GIN index on `values` serves field filters (containment).
- crm_custom_record_links: each lookup value a record holds (to a lead, deal, customer or another
  custom record), so the linked page can list its related records and a linked record cannot be
  deleted from under them.
- crm_page_layouts: per record type (lead, deal, customer, object-<key>) the admin's named
  sections and field order. No row means the default layout, which is today's page.

Every table is tenant-scoped with forced RLS. The app reads and writes them; the worker may read
them (business export, AI context).

Revision ID: 0390
Revises: 0340
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0390"
down_revision: str = "0340"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TABLES = (
    "crm_custom_objects",
    "crm_custom_records",
    "crm_custom_record_links",
    "crm_page_layouts",
)


def _tenant() -> sa.Column:
    return sa.Column(
        "tenant_id", sa.BigInteger, sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )


def _at(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "crm_custom_objects",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column("key", sa.String(40), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("plural", sa.String(60), nullable=False),
        sa.Column("icon", sa.String(30), nullable=False, server_default="box"),
        sa.Column("description", sa.String(300), nullable=False, server_default=""),
        sa.Column("fields", JSONB, nullable=False, server_default="[]"),
        sa.Column("primary_field", sa.String(40), nullable=False),
        sa.Column("role_access", JSONB, nullable=False, server_default="{}"),
        sa.Column("active", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        _at("created_at"),
        _at("updated_at"),
        sa.UniqueConstraint("tenant_id", "key", name="uq_crm_custom_objects_key"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_crm_custom_objects_tenant_id"),
        sa.CheckConstraint("key ~ '^[a-z][a-z0-9_]{0,39}$'", name="ck_crm_custom_objects_key"),
    )
    op.create_table(
        "crm_custom_records",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column("object_id", sa.BigInteger, nullable=False),
        sa.Column("title", sa.String(300), nullable=False, server_default=""),
        sa.Column("values", JSONB, nullable=False, server_default="{}"),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        _at("created_at"),
        _at("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "object_id"],
            ["crm_custom_objects.tenant_id", "crm_custom_objects.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_crm_custom_records_tenant_id"),
    )
    op.create_index(
        "ix_crm_custom_records_object", "crm_custom_records", ["tenant_id", "object_id", "id"]
    )
    op.create_index(
        "ix_crm_custom_records_values",
        "crm_custom_records",
        ["values"],
        postgresql_using="gin",
        postgresql_ops={"values": "jsonb_path_ops"},
    )
    op.create_table(
        "crm_custom_record_links",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column("record_id", sa.BigInteger, nullable=False),
        sa.Column("field_key", sa.String(40), nullable=False),
        sa.Column("target_type", sa.String(10), nullable=False),
        sa.Column("target_id", sa.BigInteger, nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "record_id"],
            ["crm_custom_records.tenant_id", "crm_custom_records.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("record_id", "field_key", name="uq_crm_custom_record_links_field"),
        sa.CheckConstraint(
            "target_type IN ('lead', 'deal', 'customer', 'record')",
            name="ck_crm_custom_record_links_type",
        ),
    )
    op.create_index(
        "ix_crm_custom_record_links_target",
        "crm_custom_record_links",
        ["tenant_id", "target_type", "target_id"],
    )
    op.create_table(
        "crm_page_layouts",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        _tenant(),
        sa.Column("record_type", sa.String(60), nullable=False),
        sa.Column("sections", JSONB, nullable=False, server_default="[]"),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id"), nullable=True),
        _at("updated_at"),
        sa.UniqueConstraint("tenant_id", "record_type", name="uq_crm_page_layouts_type"),
    )
    for table in NEW_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_only ON {table} FOR ALL "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
    tables = ", ".join(NEW_TABLES)
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tables} TO janus_app")
    op.execute(f"GRANT SELECT ON {tables} TO janus_worker")


def downgrade() -> None:
    tables = ", ".join(NEW_TABLES)
    op.execute(f"REVOKE SELECT ON {tables} FROM janus_worker")
    op.execute(f"REVOKE SELECT, INSERT, UPDATE, DELETE ON {tables} FROM janus_app")
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
