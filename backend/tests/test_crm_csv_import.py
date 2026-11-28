"""Leads from a CSV through the source pipeline: one import connection per company, an owner named
by email, round-robin only when no owner is named (docs/plans/crm-sales-readiness.md)."""

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.worker.service import run_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_ingestion import worker_factory as worker_factory

MAPPING = [
    {"rawField": "Name", "mapsTo": "name"},
    {"rawField": "Phone", "mapsTo": "phone"},
    {"rawField": "Owner", "mapsTo": "owner_email"},
]


async def _import(
    client: httpx.AsyncClient, headers: dict[str, str], body: str, key: str
) -> tuple[str, dict]:
    setup = await client.put(
        "/v1/sources/csv-import", headers=headers, json={"fieldMapping": MAPPING}
    )
    assert setup.status_code == 200, setup.text
    source_id = setup.json()["sourceId"]
    made = await client.post(
        f"/v1/sources/{source_id}/imports?fileName=leads.csv",
        headers={**headers, "Content-Type": "text/csv", "Idempotency-Key": key},
        content=body.encode(),
    )
    assert made.status_code == 202, made.text
    return source_id, made.json()


async def test_mapping_needs_a_way_to_reach_each_lead(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    no_contact = await client.put(
        "/v1/sources/csv-import",
        headers=owner.headers,
        json={"fieldMapping": [{"rawField": "Name", "mapsTo": "name"}]},
    )
    assert no_contact.status_code == 422
    twice = await client.put(
        "/v1/sources/csv-import",
        headers=owner.headers,
        json={
            "fieldMapping": [
                {"rawField": "A", "mapsTo": "phone"},
                {"rawField": "B", "mapsTo": "phone"},
            ]
        },
    )
    assert twice.status_code == 422
    # The same connection is kept and reused, not one per upload.
    first = await client.put(
        "/v1/sources/csv-import", headers=owner.headers, json={"fieldMapping": MAPPING}
    )
    again = await client.put(
        "/v1/sources/csv-import", headers=owner.headers, json={"fieldMapping": MAPPING[:2]}
    )
    assert first.json()["sourceId"] == again.json()["sourceId"]


async def test_named_owner_gets_the_lead_and_skips_round_robin(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    async with admin_engine.connect() as db:
        rep_id = await db.scalar(text("SELECT id FROM users WHERE email = 'rep@example.com'"))
    crm_id = (await client.get("/v1/crm-workspaces", headers=owner.headers)).json()[0]["id"]
    # Round-robin would hand the first lead to the owner; the file names the rep instead.
    turned_on = await client.patch(
        f"/v1/crm-workspaces/{crm_id}",
        headers=owner.headers,
        json={"assignmentMode": "round_robin", "assignmentMembers": [str(owner.user_id)]},
    )
    assert turned_on.status_code == 200, turned_on.text

    body = (
        "Name,Phone,Owner\r\n"
        "Asha,9000001101,REP@example.com\r\n"
        "Ravi,9000001102,nobody@example.com\r\n"
        "Meera,9000001103,\r\n"
    )
    source_id, batch = await _import(client, owner.headers, body, "owners-1")
    while await run_once(worker_factory):
        pass
    status = (
        await client.get(f"/v1/sources/{source_id}/imports/{batch['id']}", headers=owner.headers)
    ).json()
    assert (status["processedRows"], status["failedRows"]) == (2, 1)
    rows = (
        await client.get(
            f"/v1/sources/{source_id}/imports/{batch['id']}/rows", headers=owner.headers
        )
    ).json()
    assert [r["reason"] for r in rows if r["status"] == "failed"] == ["unknown_owner"]

    async with admin_engine.connect() as db:
        owners = dict(
            (
                await db.execute(
                    text(
                        "SELECT c.phone_e164, l.owner_id FROM leads l "
                        "JOIN contacts c ON c.id = l.contact_id WHERE l.tenant_id = :t"
                    ),
                    {"t": owner.tenant_id},
                )
            ).all()
        )
    assert owners["+919000001101"] == rep_id
    # No owner named: round-robin applies as for any source lead.
    assert owners["+919000001103"] == owner.user_id
    assert "+919000001102" not in owners


async def test_only_source_managers_can_import(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    denied = await client.put(
        "/v1/sources/csv-import", headers=rep, json={"fieldMapping": MAPPING}
    )
    assert denied.status_code == 403
