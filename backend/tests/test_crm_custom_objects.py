"""Custom objects and page layouts: definitions and values are checked, roles decide who may do
what, one company never sees another's, and lookups only point at records that exist and that the
person may see."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

SITE_VISIT = {
    "name": "Site visit",
    "plural": "Site visits",
    "icon": "map-pin",
    "fields": [
        {"key": "place", "label": "Place", "type": "text", "required": True},
        {"key": "notes", "label": "Notes", "type": "longtext"},
        {"key": "visit_on", "label": "Visit date", "type": "date"},
        {"key": "fee", "label": "Visit fee", "type": "currency"},
        {"key": "people", "label": "People", "type": "number"},
        {"key": "kind", "label": "Kind", "type": "select", "options": ["Survey", "Install"]},
        {"key": "tools", "label": "Tools", "type": "multiselect", "options": ["Drill", "Ladder"]},
        {"key": "paid", "label": "Paid", "type": "checkbox"},
        {"key": "phone", "label": "Site phone", "type": "phone"},
        {"key": "email", "label": "Site email", "type": "email"},
        {"key": "map", "label": "Map link", "type": "url"},
        {"key": "lead", "label": "Lead", "type": "lookup", "lookup": {"target": "lead"}},
    ],
    "primaryField": "place",
}


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], name: str, phone: str) -> dict:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": f"co-{phone}"},
        json={"name": name, "phone": phone},
    )
    assert made.status_code in (200, 201), made.text
    return dict(made.json())


async def test_definitions_are_checked(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers

    async def bad(body: dict, code: str) -> None:
        got = await client.post("/v1/custom-objects", headers=h, json=body)
        assert got.status_code in (409, 422), got.text
        if got.status_code != 422 or "error" in got.json():
            assert got.json()["error"]["code"] == code, got.text

    base = {**SITE_VISIT}
    await bad({**base, "icon": "rocket"}, "invalid_icon")
    await bad({**base, "fields": [*base["fields"], {**base["fields"][0]}]}, "duplicate_field")
    await bad({**base, "primaryField": "notes"}, "invalid_primary")
    await bad({**base, "primaryField": "nope"}, "invalid_primary")
    await bad(
        {
            **base,
            "fields": [{"key": "kind", "label": "Kind", "type": "select"}],
            "primaryField": "kind",
        },
        "options_required",
    )
    await bad(
        {**base, "fields": [{"key": "Bad Key", "label": "Place", "type": "text"}]},
        "invalid_field_key",
    )
    await bad(
        {**base, "fields": [*base["fields"], {"key": "x", "label": "X", "type": "lookup"}]},
        "lookup_required",
    )
    await bad(
        {
            **base,
            "fields": [
                *base["fields"],
                {
                    "key": "m",
                    "label": "M",
                    "type": "lookup",
                    "lookup": {"target": "object", "objectKey": "machine"},
                },
            ],
        },
        "lookup_object_missing",
    )
    await bad({**base, "roleAccess": {"wizard": ["view"]}}, "invalid_role")

    made = await client.post("/v1/custom-objects", headers=h, json=base)
    assert made.status_code == 201, made.text
    obj = made.json()
    assert obj["key"] == "site_visit"
    assert next(f for f in obj["fields"] if f["key"] == "place")["required"] is True
    assert (await client.post("/v1/custom-objects", headers=h, json=base)).status_code == 409

    # A field's type is fixed once saved; renaming it and removing others is fine.
    fields = [dict(f) for f in base["fields"]]
    fields[4] = {**fields[4], "type": "text"}
    changed = await client.put(
        "/v1/custom-objects/site_visit", headers=h, json={**base, "fields": fields}
    )
    assert changed.status_code == 422 and changed.json()["error"]["code"] == "field_type_locked"
    renamed = [{**base["fields"][0], "label": "Site"}, *base["fields"][1:]]
    ok = await client.put(
        "/v1/custom-objects/site_visit", headers=h, json={**base, "fields": renamed}
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["fields"][0]["label"] == "Site"

    # A second object may link to the first; the first cannot be removed while it does.
    machine = await client.post(
        "/v1/custom-objects",
        headers=h,
        json={
            "name": "Machine",
            "plural": "Machines",
            "fields": [
                {"key": "serial", "label": "Serial", "type": "text"},
                {
                    "key": "visit",
                    "label": "Last visit",
                    "type": "lookup",
                    "lookup": {"target": "object", "objectKey": "site_visit"},
                },
            ],
            "primaryField": "serial",
        },
    )
    assert machine.status_code == 201, machine.text
    gone = await client.delete("/v1/custom-objects/site_visit", headers=h)
    assert gone.status_code == 409 and gone.json()["error"]["code"] == "object_in_use"
    assert (await client.delete("/v1/custom-objects/machine", headers=h)).status_code == 204
    assert (await client.get("/v1/custom-objects/machine", headers=h)).status_code == 404

    events = (await client.get("/v1/audit/events?area=sales", headers=h)).json()["events"]
    actions = {e["action"] for e in events}
    assert {"crm.custom_object.created", "crm.custom_object.updated"} <= actions
    assert "crm.custom_object.removed" in actions


async def test_values_are_checked_listed_and_exported(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    assert (await client.post("/v1/custom-objects", headers=h, json=SITE_VISIT)).status_code == 201
    url = "/v1/custom-objects/site_visit/records"

    async def refused(values: dict, code: str = "invalid_value") -> None:
        got = await client.post(url, headers=h, json={"values": values})
        assert got.status_code == 422, (values, got.text)
        assert got.json()["error"]["code"] == code, got.text

    await refused({}, "value_required")
    await refused({"place": "   "}, "value_required")
    await refused({"place": "Pune", "nope": 1}, "unknown_field")
    await refused({"place": "Pune", "people": "ten"})
    await refused({"place": "Pune", "people": True})
    await refused({"place": "Pune", "visit_on": "31-02-2026"})
    await refused({"place": "Pune", "kind": "Repair"})
    await refused({"place": "Pune", "tools": ["Hammer"]})
    await refused({"place": "Pune", "tools": "Drill"})
    await refused({"place": "Pune", "paid": "yes"})
    await refused({"place": "Pune", "phone": "call me"})
    await refused({"place": "Pune", "email": "not-an-email"})
    await refused({"place": "Pune", "map": "maps.example.com"})
    await refused({"place": "Pune", "lead": "abc"})

    made = await client.post(
        url,
        headers=h,
        json={
            "values": {
                "place": "  Pune   plant ",
                "notes": "Line one\nLine two",
                "visit_on": "2026-12-05",
                "fee": "1,500.5",
                "people": 3,
                "kind": "Survey",
                "tools": ["Drill", "Drill", "Ladder"],
                "paid": True,
                "phone": "+91 98200 00001",
                "email": "Site@Example.com",
                "map": "https://maps.example.com/x",
            }
        },
    )
    assert made.status_code == 201, made.text
    rec = made.json()
    assert rec["title"] == "Pune plant"
    v = rec["values"]
    assert v["fee"] == "1500.50" and v["people"] == "3" and v["tools"] == ["Drill", "Ladder"]
    assert v["email"] == "site@example.com" and v["notes"] == "Line one\nLine two"
    for place, kind, fee in (("Nashik", "Install", "900"), ("Thane", "Survey", "12000")):
        got = await client.post(
            url, headers=h, json={"values": {"place": place, "kind": kind, "fee": fee}}
        )
        assert got.status_code == 201, got.text

    # A partial change keeps the rest; clearing a required field is refused.
    rid = rec["id"]
    patched = await client.patch(f"{url}/{rid}", headers=h, json={"values": {"people": "4"}})
    assert patched.status_code == 200 and patched.json()["values"]["kind"] == "Survey"
    assert (
        await client.patch(f"{url}/{rid}", headers=h, json={"values": {"place": ""}})
    ).status_code == 422

    page = (await client.get(f"{url}?f_kind=Survey&sort=fee&dir=desc", headers=h)).json()
    assert page["total"] == 2
    assert [r["title"] for r in page["items"]] == ["Thane", "Pune plant"]
    assert (await client.get(f"{url}?q=nashik", headers=h)).json()["total"] == 1
    assert (await client.get(f"{url}?f_tools=Ladder", headers=h)).json()["total"] == 1
    assert (await client.get(f"{url}?f_paid=true", headers=h)).json()["total"] == 1
    paged = (await client.get(f"{url}?sort=place&dir=asc&size=2&page=2", headers=h)).json()
    assert [r["title"] for r in paged["items"]] == ["Thane"]
    assert (await client.get(f"{url}?f_nope=1", headers=h)).status_code == 422

    csv = await client.get(f"{url}/export?f_kind=Survey", headers=h)
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    text = csv.content.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("Place,Notes,Visit date,Visit fee (₹)")
    assert "Pune plant" in text and "Nashik" not in text

    assert (await client.delete(f"{url}/{rid}", headers=h)).status_code == 204
    assert (await client.get(f"{url}/{rid}", headers=h)).status_code == 404
    events = (await client.get("/v1/audit/events?area=sales", headers=h)).json()["events"]
    actions = {e["action"] for e in events}
    assert {"crm.custom_record.created", "crm.custom_record.updated"} <= actions
    assert {"crm.custom_record.deleted", "crm.exported"} <= actions


async def test_roles_decide_what_people_may_do(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "mgr@example.com", "manager")
    )
    # Only an admin defines objects.
    assert (
        await client.post("/v1/custom-objects", headers=rep, json=SITE_VISIT)
    ).status_code == 403
    assert (await client.get("/v1/custom-objects/manage", headers=rep)).status_code == 403
    assert (
        await client.post("/v1/custom-objects", headers=owner.headers, json=SITE_VISIT)
    ).status_code == 201
    url = "/v1/custom-objects/site_visit/records"

    # By default a rep sees, adds and edits but does not delete.
    listed = (await client.get("/v1/custom-objects", headers=rep)).json()
    assert listed[0]["access"] == ["view", "create", "edit"] and listed[0]["roleAccess"] is None
    made = await client.post(url, headers=rep, json={"values": {"place": "Pune"}})
    assert made.status_code == 201, made.text
    rid = made.json()["id"]
    assert (await client.delete(f"{url}/{rid}", headers=rep)).status_code == 403

    # The admin makes reps view-only and lets managers delete.
    await client.put(
        "/v1/custom-objects/site_visit",
        headers=owner.headers,
        json={**SITE_VISIT, "roleAccess": {"agent": ["view"], "manager": ["delete"]}},
    )
    assert (await client.get("/v1/custom-objects", headers=rep)).json()[0]["access"] == ["view"]
    assert (await client.get(f"{url}/{rid}", headers=rep)).status_code == 200
    assert (await client.post(url, headers=rep, json={"values": {"place": "X"}})).status_code == 403
    assert (
        await client.patch(f"{url}/{rid}", headers=rep, json={"values": {"place": "Y"}})
    ).status_code == 403
    mgr_access = (await client.get("/v1/custom-objects", headers=manager)).json()[0]["access"]
    assert mgr_access == ["view", "delete"]

    # Hidden from reps altogether: not in their menu, and its records are not found.
    await client.put(
        "/v1/custom-objects/site_visit",
        headers=owner.headers,
        json={**SITE_VISIT, "roleAccess": {"agent": [], "manager": ["delete"]}},
    )
    assert (await client.get("/v1/custom-objects", headers=rep)).json() == []
    assert (await client.get(f"{url}/{rid}", headers=rep)).status_code == 404
    assert (await client.get("/v1/page-layouts/object-site_visit", headers=rep)).status_code == 404
    assert (await client.delete(f"{url}/{rid}", headers=manager)).status_code == 204


async def test_one_company_never_sees_another(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    first = await signup(client, mailbox)
    second = await signup(client, mailbox, "second@example.com")
    assert (
        await client.post("/v1/custom-objects", headers=first.headers, json=SITE_VISIT)
    ).status_code == 201
    rec = await client.post(
        "/v1/custom-objects/site_visit/records",
        headers=first.headers,
        json={"values": {"place": "Pune"}},
    )
    rid = rec.json()["id"]
    assert (await client.get("/v1/custom-objects", headers=second.headers)).json() == []
    assert (
        await client.get(f"/v1/custom-objects/site_visit/records/{rid}", headers=second.headers)
    ).status_code == 404
    # The second company may use the same name, and still sees only its own records.
    assert (
        await client.post("/v1/custom-objects", headers=second.headers, json=SITE_VISIT)
    ).status_code == 201
    page = (
        await client.get("/v1/custom-objects/site_visit/records", headers=second.headers)
    ).json()
    assert page["total"] == 0
    assert (
        await client.get(f"/v1/custom-objects/site_visit/records/{rid}", headers=second.headers)
    ).status_code == 404
    # Nor can it link to the first company's lead.
    lead = await _lead(client, first.headers, "Asha", "9000003001")
    linked = await client.post(
        "/v1/custom-objects/site_visit/records",
        headers=second.headers,
        json={"values": {"place": "Thane", "lead": lead["id"]}},
    )
    assert linked.status_code == 422 and linked.json()["error"]["code"] == "invalid_link"
    assert (
        await client.get(f"/v1/custom-records/related/lead/{lead['id']}", headers=second.headers)
    ).status_code == 404


async def test_lookups_point_at_real_visible_records(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    other = await accept_new(client, await invite(client, mailbox, owner, "rep2@example.com"))
    h = owner.headers
    assert (await client.post("/v1/custom-objects", headers=h, json=SITE_VISIT)).status_code == 201
    machine = {
        "name": "Machine",
        "plural": "Machines",
        "icon": "factory",
        "fields": [
            {"key": "serial", "label": "Serial", "type": "text"},
            {
                "key": "customer",
                "label": "Customer",
                "type": "lookup",
                "lookup": {"target": "contact"},
            },
            {
                "key": "visit",
                "label": "Last visit",
                "type": "lookup",
                "lookup": {"target": "object", "objectKey": "site_visit"},
            },
        ],
        "primaryField": "serial",
    }
    made = await client.post("/v1/custom-objects", headers=h, json=machine)
    assert made.status_code == 201, made.text
    assert made.json()["fields"][1]["lookup"] == {"target": "customer"}

    mine = await _lead(client, rep, "Asha", "9000004001")
    theirs = await _lead(client, other, "Bina", "9000004002")
    visits = "/v1/custom-objects/site_visit/records"
    # A lead that does not exist, or another rep's, cannot be linked.
    for lead_id in ("999999", theirs["id"]):
        got = await client.post(
            visits, headers=rep, json={"values": {"place": "P", "lead": lead_id}}
        )
        assert got.status_code == 422 and got.json()["error"]["code"] == "invalid_link", got.text
    visit = await client.post(
        visits, headers=rep, json={"values": {"place": "Pune", "lead": mine["id"]}}
    )
    assert visit.status_code == 201, visit.text
    assert visit.json()["links"]["lead"]["label"].startswith("Asha")
    visit_id = visit.json()["id"]

    rec = await client.post(
        "/v1/custom-objects/machine/records",
        headers=rep,
        json={"values": {"serial": "M-1", "customer": mine["customerId"], "visit": visit_id}},
    )
    assert rec.status_code == 201, rec.text
    # A machine's lookup to a lead id is not a site visit.
    wrong = await client.post(
        "/v1/custom-objects/machine/records",
        headers=rep,
        json={"values": {"serial": "M-2", "visit": "999999"}},
    )
    assert wrong.status_code == 422

    # The lead's page lists its site visits; the other rep may not open that list.
    related = (
        await client.get(f"/v1/custom-records/related/lead/{mine['id']}", headers=rep)
    ).json()
    assert related[0]["objectKey"] == "site_visit" and related[0]["total"] == 1
    assert related[0]["records"][0]["title"] == "Pune"
    assert (
        await client.get(f"/v1/custom-records/related/lead/{mine['id']}", headers=other)
    ).status_code == 404
    customer = (
        await client.get(f"/v1/custom-records/related/customer/{mine['customerId']}", headers=rep)
    ).json()
    assert [g["objectKey"] for g in customer] == ["machine"]
    on_visit = (
        await client.get(f"/v1/custom-records/related/record/{visit_id}", headers=rep)
    ).json()
    assert on_visit[0]["records"][0]["title"] == "M-1"

    # The other rep sees the machine but not the rep's customer behind it.
    seen = (
        await client.get(f"/v1/custom-objects/machine/records/{rec.json()['id']}", headers=other)
    ).json()
    assert seen["links"]["customer"]["visible"] is False
    assert seen["links"]["customer"]["label"] == "Not available"

    # A record others link to cannot be deleted until the link goes.
    gone = await client.delete(f"{visits}/{visit_id}", headers=h)
    assert gone.status_code == 409 and gone.json()["error"]["code"] == "record_linked"
    cleared = await client.patch(
        f"/v1/custom-objects/machine/records/{rec.json()['id']}",
        headers=h,
        json={"values": {"visit": None}},
    )
    assert cleared.status_code == 200, cleared.text
    assert (await client.delete(f"{visits}/{visit_id}", headers=h)).status_code == 204

    # The picker offers only what the person may see.
    found = (await client.get("/v1/custom-records/search?target=lead&q=", headers=rep)).json()
    assert [r["label"] for r in found] == ["Asha"]


async def test_page_layouts(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    h = owner.headers
    fields = []
    for name in ("Fabric", "Metres", "GST category"):
        made = await client.post(
            "/v1/custom-fields",
            headers=h,
            json={"entityType": "lead", "fieldName": name, "fieldType": "text"},
        )
        fields.append(made.json()["id"])

    # The default is today's page: one "More details" section, fields in their order.
    default = (await client.get("/v1/page-layouts/lead", headers=rep)).json()
    assert default["isDefault"] is True
    assert [s["title"] for s in default["sections"]] == ["More details"]
    assert [f["label"] for f in default["sections"][0]["fields"]] == [
        "Fabric",
        "Metres",
        "GST category",
    ]

    body = {
        "sections": [
            {"title": "Billing", "fields": [f"cf:{fields[2]}"]},
            {"title": "Order", "fields": [f"cf:{fields[1]}", f"cf:{fields[0]}"]},
        ]
    }
    assert (await client.put("/v1/page-layouts/lead", headers=rep, json=body)).status_code == 403
    saved = await client.put("/v1/page-layouts/lead", headers=h, json=body)
    assert saved.status_code == 200, saved.text
    got = (await client.get("/v1/page-layouts/lead", headers=rep)).json()
    assert got["isDefault"] is False
    assert [[f["label"] for f in s["fields"]] for s in got["sections"]] == [
        ["GST category"],
        ["Metres", "Fabric"],
    ]
    # Unknown or repeated fields are refused.
    bad = {"sections": [{"title": "X", "fields": ["cf:999999"]}]}
    assert (await client.put("/v1/page-layouts/lead", headers=h, json=bad)).status_code == 422
    twice = {"sections": [{"title": "X", "fields": [f"cf:{fields[0]}", f"cf:{fields[0]}"]}]}
    assert (await client.put("/v1/page-layouts/lead", headers=h, json=twice)).status_code == 422
    # A field added later shows at the end of the last section.
    await client.post(
        "/v1/custom-fields",
        headers=h,
        json={"entityType": "lead", "fieldName": "Colour", "fieldType": "text"},
    )
    got = (await client.get("/v1/page-layouts/lead", headers=h)).json()
    assert [f["label"] for f in got["sections"][-1]["fields"]] == ["Metres", "Fabric", "Colour"]
    # Deals keep their own (default) layout.
    assert (await client.get("/v1/page-layouts/deal", headers=h)).json()["isDefault"] is True
    reset = await client.delete("/v1/page-layouts/lead", headers=h)
    assert reset.status_code == 200 and reset.json()["isDefault"] is True

    # A custom object's layout arranges its own fields.
    assert (await client.post("/v1/custom-objects", headers=h, json=SITE_VISIT)).status_code == 201
    layout = (await client.get("/v1/page-layouts/object-site_visit", headers=h)).json()
    assert (
        layout["sections"][0]["title"] == "Details" and len(layout["sections"][0]["fields"]) == 12
    )
    saved = await client.put(
        "/v1/page-layouts/object-site_visit",
        headers=h,
        json={
            "sections": [
                {"title": "Where", "fields": ["place", "map"]},
                {"title": "Rest", "fields": []},
            ]
        },
    )
    assert saved.status_code == 200
    rest = saved.json()["sections"][1]["fields"]
    assert len(rest) == 10 and rest[0]["ref"] == "notes"
    assert (await client.get("/v1/page-layouts/object-nothing", headers=h)).status_code == 404
    events = (await client.get("/v1/audit/events?area=sales", headers=h)).json()["events"]
    assert {"crm.page_layout.updated", "crm.page_layout.reset"} <= {e["action"] for e in events}


async def test_page_layouts_arrange_built_in_fields(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    h = owner.headers
    made = await client.post(
        "/v1/custom-fields",
        headers=h,
        json={"entityType": "contact", "fieldName": "Fabric", "fieldType": "text"},
    )
    fabric = made.json()["id"]

    # The default is today's page: built-in fields all in their usual place, none hidden.
    default = (await client.get("/v1/page-layouts/customer", headers=rep)).json()
    assert default["isDefault"] is True
    assert [f["label"] for f in default["sections"][0]["fields"]] == ["Fabric"]
    assert default["hidden"] == []
    standard = {f["ref"]: f for f in default["standard"]}
    assert {"bi:name", "bi:phone", "bi:gstin", "bi:place_of_supply"} <= set(standard)
    assert standard["bi:name"]["required"] is True and standard["bi:gstin"]["builtin"] is True
    deal = (await client.get("/v1/page-layouts/deal", headers=rep)).json()
    assert {"bi:amount", "bi:expected_close", "bi:stage"} <= {f["ref"] for f in deal["standard"]}

    # Built-in fields sit in sections beside custom ones; one is hidden from the page.
    body = {
        "sections": [
            {"title": "Billing", "fields": ["bi:gstin", f"cf:{fabric}", "bi:place_of_supply"]},
            {"title": "Reach", "fields": ["bi:phone"]},
        ],
        "hidden": ["bi:credit_limit"],
    }
    by_rep = await client.put("/v1/page-layouts/customer", headers=rep, json=body)
    assert by_rep.status_code == 403
    saved = await client.put("/v1/page-layouts/customer", headers=h, json=body)
    assert saved.status_code == 200, saved.text
    got = (await client.get("/v1/page-layouts/customer", headers=rep)).json()
    assert got["isDefault"] is False
    assert [[f["ref"] for f in s["fields"]] for s in got["sections"]] == [
        ["bi:gstin", f"cf:{fabric}", "bi:place_of_supply"],
        ["bi:phone"],
    ]
    assert [f["ref"] for f in got["hidden"]] == ["bi:credit_limit"]
    rest = {f["ref"] for f in got["standard"]}
    assert "bi:email" in rest and "bi:gstin" not in rest and "bi:credit_limit" not in rest

    async def refused(record_type: str, layout: dict) -> bool:
        put = await client.put(f"/v1/page-layouts/{record_type}", headers=h, json=layout)
        return put.status_code == 422

    empty = [{"title": "X", "fields": []}]
    # A built-in field of another record type, or one Janus does not have, is refused.
    assert await refused("customer", {"sections": [{"title": "X", "fields": ["bi:amount"]}]})
    assert await refused("customer", {"sections": [{"title": "X", "fields": ["bi:nothing"]}]})
    # Required fields cannot be hidden; only built-in fields can be; a field is hidden or placed.
    assert await refused("customer", {"sections": empty, "hidden": ["bi:name"]})
    assert await refused("deal", {"sections": empty, "hidden": ["bi:stage"]})
    assert await refused("customer", {"sections": empty, "hidden": [f"cf:{fabric}"]})
    both = {"sections": [{"title": "X", "fields": ["bi:phone"]}], "hidden": ["bi:phone"]}
    assert await refused("customer", both)
    # The refused saves changed nothing.
    again = (await client.get("/v1/page-layouts/customer", headers=h)).json()
    assert [f["ref"] for f in again["hidden"]] == ["bi:credit_limit"]
    # A custom object has no built-in fields to place or hide.
    assert (await client.post("/v1/custom-objects", headers=h, json=SITE_VISIT)).status_code == 201
    obj = (await client.get("/v1/page-layouts/object-site_visit", headers=h)).json()
    assert obj["standard"] == [] and obj["hidden"] == []
    assert await refused("object-site_visit", {"sections": empty, "hidden": ["bi:phone"]})

    # Required built-ins can still be moved; resetting brings back today's page.
    moved = {"sections": [{"title": "Who", "fields": ["bi:name"]}], "hidden": ["bi:email"]}
    lead = await client.put("/v1/page-layouts/lead", headers=h, json=moved)
    assert lead.status_code == 200, lead.text
    assert [f["ref"] for f in lead.json()["sections"][0]["fields"]] == ["bi:name"]
    reset = (await client.delete("/v1/page-layouts/customer", headers=h)).json()
    assert reset["isDefault"] is True and reset["hidden"] == []
    assert [f["ref"] for f in reset["standard"]] == [f["ref"] for f in default["standard"]]
    events = (await client.get("/v1/audit/events?area=sales", headers=h)).json()["events"]
    updates = [e for e in events if e["action"] == "crm.page_layout.updated"]
    assert any("Credit limit" in str(e.get("details")) for e in updates)
