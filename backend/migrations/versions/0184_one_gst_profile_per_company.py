"""One GST profile per customer company.

A customer's GSTIN, place of supply, payment terms and credit limit were kept on both the person
(contacts, migration 0115) and their company (crm_accounts, 0127), and quotes read the company's.
From now on the company holds them for all its people; only an individual customer (no company)
keeps their own place of supply, terms and credit limit. A GSTIN always belongs to a business, so
it always sits on a company.

This migration only copies data, it never deletes any:
1. People whose company name is set but who were never put in that company's account are put in
   it (the account is created if it is new), the way new people are.
2. A person with a GSTIN and no company is a registered business trading under their own name:
   a company account is made for them, named after them (with the GSTIN added if that name is
   already another company's), and they are put in it.
3. Each company takes any billing detail it lacks from the first of its people that has it.
The people's own columns are left as they were (no longer read for people in a company), so
nothing is lost, even where a person's GSTIN differed from their company's.

Revision ID: 0184
Revises: 0183
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0184"
down_revision: str = "0183"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME_KEY = "lower(regexp_replace(btrim({col}), '\\s+', ' ', 'g'))"
COLUMNS = ("gstin", "place_of_supply", "payment_terms", "credit_limit")


def _key(name: str) -> str:
    return " ".join(name.split()).lower()


def upgrade() -> None:
    bind = op.get_bind()
    key = NAME_KEY.format(col="c.company")

    # 1. People with a company name but no account join it.
    op.execute(
        f"""
        INSERT INTO crm_accounts (tenant_id, name, name_key)
        SELECT DISTINCT ON (c.tenant_id, {key}) c.tenant_id, btrim(c.company), {key}
        FROM contacts c
        WHERE c.account_id IS NULL AND btrim(coalesce(c.company, '')) <> ''
        ORDER BY c.tenant_id, {key}, c.id
        ON CONFLICT ON CONSTRAINT uq_crm_accounts_tenant_name DO NOTHING
        """
    )
    op.execute(
        f"""
        UPDATE contacts c SET account_id = a.id
        FROM crm_accounts a
        WHERE c.account_id IS NULL AND btrim(coalesce(c.company, '')) <> ''
          AND a.tenant_id = c.tenant_id AND a.name_key = {key}
        """
    )

    # 2. A person with a GSTIN and no company gets a company of their own name.
    rows = bind.execute(
        sa.text(
            "SELECT id, tenant_id, name, upper(btrim(gstin)) AS gstin FROM contacts "
            "WHERE account_id IS NULL AND btrim(coalesce(gstin, '')) <> '' ORDER BY id"
        )
    ).all()
    for row in rows:
        base = " ".join((row.name or "").split())[:160] or f"GSTIN {row.gstin}"
        name = base
        taken = bind.scalar(
            sa.text("SELECT 1 FROM crm_accounts WHERE tenant_id = :t AND name_key = :k"),
            {"t": row.tenant_id, "k": _key(name)},
        )
        if taken:
            name = f"{base} ({row.gstin})"
            taken = bind.scalar(
                sa.text("SELECT 1 FROM crm_accounts WHERE tenant_id = :t AND name_key = :k"),
                {"t": row.tenant_id, "k": _key(name)},
            )
            if taken:
                name = f"{base} ({row.gstin}, {row.id})"
        account_id = bind.scalar(
            sa.text(
                "INSERT INTO crm_accounts (tenant_id, name, name_key) VALUES (:t, :n, :k) "
                "RETURNING id"
            ),
            {"t": row.tenant_id, "n": name, "k": _key(name)},
        )
        bind.execute(
            sa.text("UPDATE contacts SET account_id = :a, company = :n WHERE id = :c"),
            {"a": account_id, "n": name, "c": row.id},
        )

    # 3. Each company fills what it lacks from the first of its people that has it.
    for column in COLUMNS:
        blank = f"{column} IS NOT NULL"
        if column != "credit_limit":
            blank += f" AND btrim({column}) <> ''"
        op.execute(
            f"""
            UPDATE crm_accounts a SET {column} = src.{column}
            FROM (
              SELECT DISTINCT ON (account_id) account_id, {column}
              FROM contacts WHERE account_id IS NOT NULL AND {blank}
              ORDER BY account_id, id
            ) src
            WHERE src.account_id = a.id AND a.{column} IS NULL
            """
        )
    # GSTINs are kept in capitals, as the app writes them.
    op.execute("UPDATE crm_accounts SET gstin = upper(btrim(gstin)) WHERE gstin IS NOT NULL")


def downgrade() -> None:
    # Only copies were made and the people's own columns were never touched; the accounts made
    # for people stay, as companies a person could have added.
    pass
