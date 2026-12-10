"""Custom records follow field access like every CRM record: for someone with Deal value and Phone
hidden, record text reads scrubbed in the list, record, related panel, picker and export, search
does not find a hidden figure, the lookup picker neither shows nor matches a hidden phone, a field
keyed like a hidden one is left out, and saving what they were shown keeps what was stored while
a changed text still carrying a hidden marker is refused."""

import csv
import io

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, api_routes, invite, signup

VISIT = {
    "name": "Site visit",
    "plural": "Site visits",
    "icon": "map-pin",
    "fields": [
        {"key": "visit_title", "label": "Visit", "type": "text", "required": True},
        {"key": "fee", "label": "Visit fee", "type": "currency"},
        {"key": "phone", "label": "Site phone", "type": "phone"},
        {"key": "lead", "label": "Lead", "type": "lookup", "lookup": {"target": "lead"}},
        {"key": "buyer", "label": "Customer", "type": "lookup", "lookup": {"target": "customer"}},
    ],
    "primaryField": "visit_title",
}
TEXT = "FLS visit agreed ₹2,40,000 call 98111 77702"
SHOWN = "FLS visit agreed ₹ (hidden) call (phone hidden)"


def test_custom_record_routes_apply_field_access() -> None:
    """Records are field-secured; the object definitions and layouts beside them are settings."""
    from janus_api.crm.custom_objects_router import router
    from janus_api.crm.field_security import FieldSecureRoute

    routes = [
        r
        for path, r in api_routes(router.routes)
        if "/records" in path or "/custom-records/" in path
    ]
    assert len(routes) == 8
    assert all(isinstance(r, FieldSecureRoute) for r in routes), [
        r.path for r in routes if not isinstance(r, FieldSecureRoute)
    ]


async def test_custom_records_follow_hidden_fields(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    o = owner.headers
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "adm@example.com", "admin")
    )
    lead = await client.post(
        "/v1/leads",
        headers={**o, "Idempotency-Key": "fa-1"},
        json={"name": "Kiran Patel", "phone": "9876541205", "company": "Patel Textiles"},
    )
    assert lead.status_code == 201, lead.text
    lead_id = lead.json()["id"]
    nameless = await client.post(
        "/v1/leads", headers={**o, "Idempotency-Key": "fa-2"}, json={"phone": "9876541206"}
    )
    assert nameless.status_code == 201, nameless.text
    customer = nameless.json()["customerId"]
    assert (await client.post("/v1/custom-objects", headers=o, json=VISIT)).status_code == 201
    values = {"visit_title": TEXT, "fee": "1500", "phone": "98111 77702", "lead": lead_id}
    made = await client.post(
        "/v1/custom-objects/site_visit/records",
        headers=o,
        json={"values": {**values, "buyer": customer}},
    )
    assert made.status_code == 201, made.text
    rid = made.json()["id"]

    roles = (await client.get("/v1/field-access", headers=o)).json()["roles"]
    role = next(x["id"] for x in roles if x["name"] == "admin")
    rule = {"amount": "hidden", "phone": "hidden", "email": "hidden"}
    put = await client.put(f"/v1/field-access/{role}", headers=o, json={"fields": rule})
    assert put.status_code == 200, put.text

    async def get(path: str, who: dict[str, str]) -> object:
        got = await client.get(path, headers=who)
        assert got.status_code == 200, got.text
        return got.json()

    # The lookup picker: no phone shown or matched; a nameless lead or customer is not its number.
    picked = await get("/v1/custom-records/search?target=lead&q=Patel", admin)
    assert picked == [{"id": lead_id, "label": "Kiran Patel", "detail": "Patel Textiles"}]
    for target in ("lead", "customer"):
        for q in ("9876541205", "9876541206"):
            assert await get(f"/v1/custom-records/search?target={target}&q={q}", admin) == []
    everyone = await get("/v1/custom-records/search?target=customer&q=", admin)
    assert isinstance(everyone, list)
    assert {"id": customer, "label": f"Customer #{customer}", "detail": ""} in everyone
    assert "98765" not in str(everyone)

    # The list, the record, search and the related panel read the text as scrubbed.
    page = await get("/v1/custom-objects/site_visit/records?q=FLS", admin)
    assert isinstance(page, dict) and page["total"] == 1
    item = page["items"][0]
    assert item["title"] == SHOWN and item["values"]["visit_title"] == SHOWN
    assert "phone" not in item["values"] and item["values"]["fee"] == "1500.00"
    assert item["links"]["buyer"]["label"] == f"Customer #{customer}"
    shown = await get(f"/v1/custom-objects/site_visit/records/{rid}", admin)
    assert shown == item
    for q in ("2,40,000", "98111", "77702"):
        found = await get(f"/v1/custom-objects/site_visit/records?q={q}", admin)
        assert isinstance(found, dict) and found["total"] == 0, q
    filtered = await get("/v1/custom-objects/site_visit/records?f_phone=98111", admin)
    assert isinstance(filtered, dict) and filtered["total"] == 1  # a hidden field filters nothing
    sorted_ = await client.get("/v1/custom-objects/site_visit/records?sort=phone", headers=admin)
    assert sorted_.status_code == 200, sorted_.text
    related = await get(f"/v1/custom-records/related/lead/{lead_id}", admin)
    assert isinstance(related, list) and related[0]["records"][0]["title"] == SHOWN
    assert (
        await get("/v1/custom-records/search?target=object&object=site_visit&q=98111", admin) == []
    )
    assert await get("/v1/custom-records/search?target=object&object=site_visit&q=FLS", admin) == [
        {"id": rid, "label": SHOWN, "detail": ""}
    ]

    # The export is the list as they read it.
    file = await client.get("/v1/custom-objects/site_visit/records/export", headers=admin)
    assert file.status_code == 200, file.text
    rows = list(csv.reader(io.StringIO(file.content.decode("utf-8-sig"))))
    assert "Site phone" not in rows[0] and "Visit fee (₹)" in rows[0]
    assert SHOWN in rows[1] and "98111" not in file.text and "2,40,000" not in file.text
    assert "98765" not in file.text

    # Saving the form as shown keeps the stored text and phone; changing the hidden phone is not
    # allowed.
    back = {**item["values"], "phone": None, "visit_title": SHOWN}
    saved = await client.patch(
        f"/v1/custom-objects/site_visit/records/{rid}", headers=admin, json={"values": back}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["updatedAt"] == item["updatedAt"]  # nothing changed, no "Changed by"
    # A changed text still carrying a hidden marker is refused, as on tasks, leads and deals.
    edited = await client.patch(
        f"/v1/custom-objects/site_visit/records/{rid}",
        headers=admin,
        json={"values": {"visit_title": f"{SHOWN} - moved to Monday"}},
    )
    assert edited.status_code == 422, edited.text
    error = edited.json()["error"]
    assert error["code"] == "text_has_hidden_values" and error["detail"] == {"field": "visit_title"}
    assert error["message"].startswith("Visit: this text contains hidden values")
    refused = await client.patch(
        f"/v1/custom-objects/site_visit/records/{rid}",
        headers=admin,
        json={"values": {"phone": "9000000000"}},
    )
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "field_read_only"

    # The Owner sees and finds everything as typed.
    mine = await get(f"/v1/custom-objects/site_visit/records/{rid}", o)
    assert isinstance(mine, dict)
    assert mine["title"] == TEXT and mine["values"]["phone"] == "98111 77702"
    found = await get("/v1/custom-objects/site_visit/records?q=98111", o)
    assert isinstance(found, dict) and found["total"] == 1
    picked = await get("/v1/custom-records/search?target=lead&q=9876541205", o)
    assert picked == [
        {"id": lead_id, "label": "Kiran Patel", "detail": "+919876541205 · Patel Textiles"}
    ]

    # Their own text, with no hidden marker, is saved.
    plain = await client.patch(
        f"/v1/custom-objects/site_visit/records/{rid}",
        headers=admin,
        json={"values": {"visit_title": "Visit moved to Monday"}},
    )
    assert plain.status_code == 200 and plain.json()["title"] == "Visit moved to Monday"
