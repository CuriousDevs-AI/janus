"""Custom fields can be made (dropdowns too), filled in on a record, and are checked by type."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def test_custom_fields_are_made_filled_and_checked(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))

    async def field(name: str, kind: str, entity: str = "lead", **more: object) -> dict:
        made = await client.post(
            "/v1/custom-fields",
            headers=owner.headers,
            json={"entityType": entity, "fieldName": name, "fieldType": kind, **more},
        )
        assert made.status_code == 201, made.text
        return dict(made.json())

    fabric = await field("Fabric", "select", fieldOptions=["Cotton", "Silk", " Silk "])
    assert fabric["options"] == ["Cotton", "Silk"]
    no_choices = await client.post(
        "/v1/custom-fields",
        headers=owner.headers,
        json={"entityType": "lead", "fieldName": "Empty", "fieldType": "select"},
    )
    assert no_choices.status_code == 422
    metres = await field("Metres", "number", required=True)
    gstin = await field("GST category", "text", entity="contact")

    lead = await client.post(
        "/v1/leads",
        headers={**rep, "Idempotency-Key": "cf-1"},
        json={"name": "Asha", "phone": "9000002001"},
    )
    lead_id = lead.json()["id"]
    base = f"/v1/custom-field-values/lead/{lead_id}"
    assert (
        await client.put(f"{base}/{fabric['id']}", headers=rep, json={"valueText": "Silk"})
    ).status_code == 200
    assert (
        await client.put(f"{base}/{fabric['id']}", headers=rep, json={"valueText": "Wool"})
    ).status_code == 422
    assert (
        await client.put(f"{base}/{metres['id']}", headers=rep, json={"valueText": "ten"})
    ).status_code == 422
    assert (await client.put(f"{base}/{metres['id']}", headers=rep, json={})).status_code == 422
    assert (
        await client.put(f"{base}/{metres['id']}", headers=rep, json={"valueNumber": "120"})
    ).status_code == 200
    # A customer's field is not a lead's.
    assert (
        await client.put(f"{base}/{gstin['id']}", headers=rep, json={"valueText": "B2B"})
    ).status_code == 404
    got = {v["fieldName"]: v for v in (await client.get(base, headers=rep)).json()}
    assert got["Fabric"]["valueText"] == "Silk" and got["Metres"]["valueNumber"] == "120.00"
