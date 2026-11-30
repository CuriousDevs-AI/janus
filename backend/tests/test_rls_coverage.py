"""Every company table is isolated by row-level security, and the API role can use it."""

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import signup

# Tables with a tenant_id that are intentionally readable across companies. Keep this empty
# unless the table holds no company's records; anything added needs a written reason.
SHARED_ON_PURPOSE: set[str] = set()


async def test_every_tenant_table_has_row_level_security(admin_engine: AsyncEngine) -> None:
    async with admin_engine.connect() as db:
        rows = await db.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, c.relispartition,"
                " has_table_privilege('janus_app', c.oid, 'SELECT') AS app_reads"
                " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
                " AND EXISTS (SELECT 1 FROM information_schema.columns col"
                "   WHERE col.table_schema = 'public' AND col.table_name = c.relname"
                "   AND col.column_name = 'tenant_id')"
            )
        )
        tables = rows.all()
    assert tables
    unprotected = sorted(
        t.relname
        for t in tables
        if t.relname not in SHARED_ON_PURPOSE and not (t.relrowsecurity and t.relforcerowsecurity)
    )
    assert unprotected == [], f"Tenant tables without forced RLS: {unprotected}"
    # Partitions (the daily raw_events tables) are reached only through their parent, which is
    # where Postgres checks privileges; they keep forced RLS but grant nothing directly.
    unreadable = sorted(t.relname for t in tables if not t.app_reads and not t.relispartition)
    assert unreadable == [], f"Tenant tables janus_app cannot read: {unreadable}"


async def test_one_company_cannot_see_or_write_another_companys_rows(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    await signup(client, mailbox, "first@example.com")
    await signup(client, mailbox, "second@example.com")
    async with admin_engine.begin() as db:
        first, second = (await db.scalars(text("SELECT id FROM tenants ORDER BY id"))).all()[:2]
        await db.execute(
            text("INSERT INTO crm_tags (tenant_id, name) VALUES (:t, 'vip')"), {"t": first}
        )

    try:
        async with admin_engine.connect() as db:
            await db.execute(text("SET ROLE janus_app"))
            for tenant, expected in ((first, 1), (second, 0)):
                await db.execute(
                    text("SELECT set_config('app.tenant_id', :t, false)"), {"t": str(tenant)}
                )
                seen = await db.scalar(text("SELECT count(*) FROM crm_tags"))
                assert seen == expected

            # Writing a row for the other company is refused by the policy's WITH CHECK.
            with pytest.raises(DBAPIError):
                await db.execute(
                    text("INSERT INTO crm_tags (tenant_id, name) VALUES (:t, 'stolen')"),
                    {"t": first},
                )
            await db.rollback()
    finally:
        # The shared clean-up deletes companies but does not truncate crm_tags.
        async with admin_engine.begin() as db:
            await db.execute(text("DELETE FROM crm_tags"))


async def test_web_form_slugs_and_public_submission_work_across_companies(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    """A form is found by slug before the visitor has a company, which RLS alone would hide."""
    first = await signup(client, mailbox, "first@example.com")
    second = await signup(client, mailbox, "second@example.com")
    form = {
        "name": "Contact us",
        "slug": "contact-us",
        "fieldsConfig": [
            {"name": "name", "label": "Name"},
            {"name": "phone", "label": "Phone", "mapTo": "phone"},
        ],
    }
    try:
        made = await client.post("/v1/web-forms", headers=first.headers, json=form)
        assert made.status_code == 201, made.text

        # Another company cannot take the same slug, though it cannot see the first form.
        taken = await client.post("/v1/web-forms", headers=second.headers, json=form)
        assert taken.status_code == 409
        assert taken.json()["error"]["code"] == "slug_taken"

        sent = await client.post(
            "/v1/web-forms/contact-us/submit",
            json={"data": {"name": "Asha", "phone": "9876543210"}},
        )
        assert sent.status_code == 201, sent.text

        missing = await client.post("/v1/web-forms/nope/submit", json={"data": {}})
        assert missing.status_code == 404
    finally:
        async with admin_engine.begin() as db:
            await db.execute(text("DELETE FROM crm_web_forms"))
