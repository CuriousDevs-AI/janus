"""Accounts: a company customer with many people.

crm_accounts holds the company (name, GSTIN, state for GST, payment terms, credit limit, owner);
contacts.account_id puts each person in their company. Existing contacts are grouped by their
company text (same name, ignoring case and extra spaces), and an account takes its billing fields
from the first of its people that has them. People without a company stay individual customers.

Revision ID: 0127
Revises: 0126
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0127"
down_revision: str = "0126"
branch_labels = None
depends_on = None

NAME_KEY = "lower(regexp_replace(btrim({col}), '\\s+', ' ', 'g'))"


def upgrade() -> None:
    op.create_table(
        "crm_accounts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        sa.Column("tenant_id", sa.BigInteger(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        # The name as it is compared: lower case, single spaces. One account per name.
        sa.Column("name_key", sa.String(200), nullable=False),
        sa.Column("gstin", sa.String(15), nullable=True),
        sa.Column("place_of_supply", sa.String(60), nullable=True),
        sa.Column("payment_terms", sa.String(30), nullable=True),
        sa.Column("credit_limit", sa.BigInteger(), nullable=True),
        sa.Column("industry", sa.String(80), nullable=False, server_default=""),
        sa.Column("website", sa.String(200), nullable=False, server_default=""),
        sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "name_key", name="uq_crm_accounts_tenant_name"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_crm_accounts_tenant_id"),
    )
    op.execute("ALTER TABLE crm_accounts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE crm_accounts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_access ON crm_accounts USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON crm_accounts TO janus_app")
    # Lead capture runs in the worker too, and joins or creates the account there.
    op.execute("GRANT SELECT, INSERT, UPDATE ON crm_accounts TO janus_worker")
    op.execute(
        """DO $$ DECLARE s text; BEGIN
          FOR s IN SELECT seq.relname FROM pg_class seq
            JOIN pg_depend d ON d.objid = seq.oid AND d.deptype IN ('a', 'i')
            JOIN pg_class t ON t.oid = d.refobjid
            WHERE seq.relkind = 'S' AND t.relname = 'crm_accounts'
          LOOP
            EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %I TO janus_app, janus_worker', s);
          END LOOP;
        END $$"""
    )

    op.add_column("contacts", sa.Column("account_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_contacts_account",
        "contacts",
        "crm_accounts",
        ["account_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_contacts_tenant_account", "contacts", ["tenant_id", "account_id"])

    key = NAME_KEY.format(col="c.company")
    op.execute(
        f"""
        INSERT INTO crm_accounts (tenant_id, name, name_key)
        SELECT DISTINCT ON (c.tenant_id, {key}) c.tenant_id, btrim(c.company), {key}
        FROM contacts c
        WHERE btrim(coalesce(c.company, '')) <> ''
        ORDER BY c.tenant_id, {key}, c.id
        """
    )
    op.execute(
        f"""
        UPDATE contacts c SET account_id = a.id
        FROM crm_accounts a
        WHERE a.tenant_id = c.tenant_id AND a.name_key = {key}
        """
    )
    # Billing details move up from the first person who has them.
    for column in ("gstin", "place_of_supply", "payment_terms", "credit_limit"):
        op.execute(
            f"""
            UPDATE crm_accounts a SET {column} = src.{column}
            FROM (
              SELECT DISTINCT ON (account_id) account_id, {column}
              FROM contacts WHERE account_id IS NOT NULL AND {column} IS NOT NULL
              ORDER BY account_id, id
            ) src
            WHERE src.account_id = a.id AND a.{column} IS NULL
            """
        )


def downgrade() -> None:
    op.drop_index("ix_contacts_tenant_account", table_name="contacts")
    op.drop_constraint("fk_contacts_account", "contacts", type_="foreignkey")
    op.drop_column("contacts", "account_id")
    op.drop_table("crm_accounts")
