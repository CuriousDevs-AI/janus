"""Duplicate customers are found the way they really happen, and merging keeps everything."""

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import signup


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], key: str, **body: str) -> dict:
    made = await client.post("/v1/leads", headers={**headers, "Idempotency-Key": key}, json=body)
    assert made.status_code in (200, 201), made.text
    return dict(made.json())


async def test_same_person_twice_is_found_and_merged_into_one(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    # One buyer, entered twice: once from a call (phone), once from the website (email).
    first = await _lead(
        client, owner.headers, "d1", name="Ravi Shah", phone="9000001001", company="Shah Traders"
    )
    second = await _lead(
        client, owner.headers, "d2", name="ravi  shah", email="ravi@shah.in", company="SHAH TRADERS"
    )
    await _lead(client, owner.headers, "d3", name="Someone Else", phone="9000001002")
    async with admin_engine.begin() as db:
        for lead in (first, second):
            lead["contactId"] = str(
                await db.scalar(
                    text("SELECT contact_id FROM leads WHERE id = :id"), {"id": int(lead["id"])}
                )
            )

    groups = (await client.get("/v1/duplicates/contact", headers=owner.headers)).json()
    assert len(groups) == 1 and groups[0]["matchField"] == "name_company"
    ids = {e["id"] for e in groups[0]["entities"]}
    assert ids == {first["contactId"], second["contactId"]}

    merged = await client.post(
        f"/v1/duplicates/{groups[0]['id']}/merge",
        headers=owner.headers,
        json={"winnerId": first["contactId"]},
    )
    assert merged.status_code == 200, merged.text
    async with admin_engine.begin() as db:
        kept = (
            await db.execute(
                text("SELECT phone_e164, email FROM contacts WHERE id = :id"),
                {"id": int(first["contactId"])},
            )
        ).one()
        leads = await db.scalar(
            text("SELECT count(*) FROM leads WHERE contact_id = :id"),
            {"id": int(first["contactId"])},
        )
        gone = await db.scalar(
            text("SELECT archived_at IS NOT NULL FROM contacts WHERE id = :id"),
            {"id": int(second["contactId"])},
        )
    # The kept customer now has both the phone and the email, and both leads.
    assert kept == ("+919000001001", "ravi@shah.in") and leads == 2 and gone
    assert (await client.get("/v1/duplicates/contact", headers=owner.headers)).json() == []
