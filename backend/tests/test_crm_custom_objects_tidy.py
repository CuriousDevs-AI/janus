# ruff: noqa: F811  (shared fixtures are imported, then used by name)
"""Custom objects tidy-up: a removed record type comes back with its records or is deleted for
good only when nothing links to it; links never point at deleted, merged or erased records; the
list exports to Excel; one company never touches another's removed types."""

import importlib.util
import io
from pathlib import Path
from typing import Any

import httpx
import pytest
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.crm import custom_objects_router
from tests.conftest import Mailbox
from tests.helpers import signup
from tests.test_crm_custom_objects import SITE_VISIT, _lead
from tests.test_crm_duplicates import _scan, worker  # noqa: F401

VISITS = "/v1/custom-objects/site_visit/records"
# A visit must name its lead; a machine may name its customer.
VISIT_NEEDS_LEAD = {
    **SITE_VISIT,
    "fields": [
        *(f for f in SITE_VISIT["fields"] if f["key"] != "lead"),
        {
            "key": "lead",
            "label": "Lead",
            "type": "lookup",
            "lookup": {"target": "lead"},
            "required": True,
        },
    ],
}
MACHINE = {
    "name": "Machine",
    "plural": "Machines",
    "fields": [
        {"key": "serial", "label": "Serial", "type": "text"},
        {"key": "customer", "label": "Customer", "type": "lookup", "lookup": {"target": "contact"}},
        {"key": "deal", "label": "Deal", "type": "lookup", "lookup": {"target": "deal"}},
    ],
    "primaryField": "serial",
}


async def _links(engine: AsyncEngine, record_id: str) -> list[tuple[str, str, int]]:
    async with engine.begin() as db:
        rows = await db.execute(
            text(
                "SELECT field_key, target_type, target_id FROM crm_custom_record_links "
                "WHERE record_id = :r ORDER BY field_key"
            ),
            {"r": int(record_id)},
        )
        return [tuple(r) for r in rows.all()]  # type: ignore[misc]


async def test_removed_type_is_restored_or_deleted_for_good(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    other = await signup(client, mailbox, "second@example.com")
    h = owner.headers
    assert (await client.post("/v1/custom-objects", headers=h, json=SITE_VISIT)).status_code == 201
    made = await client.post(VISITS, headers=h, json={"values": {"place": "Pune"}})
    assert made.status_code == 201, made.text

    assert (await client.delete("/v1/custom-objects/site_visit", headers=h)).status_code == 204
    removed = (await client.get("/v1/custom-objects/manage/removed", headers=h)).json()
    assert [(r["key"], r["records"], r["linkedBy"]) for r in removed] == [("site_visit", 1, [])]
    assert (await client.get(VISITS, headers=h)).status_code == 404

    # Another company sees none of it and can neither restore nor delete it.
    assert (
        await client.get("/v1/custom-objects/manage/removed", headers=other.headers)
    ).json() == []
    for path, body in (("restore", None), ("purge", {"confirm": "Site visits"})):
        got = await client.post(
            f"/v1/custom-objects/site_visit/{path}", headers=other.headers, json=body
        )
        assert got.status_code == 404, got.text

    # Restoring brings the record type back with its record.
    back = await client.post("/v1/custom-objects/site_visit/restore", headers=h)
    assert back.status_code == 200, back.text
    assert back.json()["records"] == 1
    page = (await client.get(VISITS, headers=h)).json()
    assert [r["title"] for r in page["items"]] == ["Pune"]
    assert (await client.get("/v1/custom-objects/manage/removed", headers=h)).json() == []
    # Only a removed type can be restored or deleted for good.
    assert (
        await client.post("/v1/custom-objects/site_visit/restore", headers=h)
    ).status_code == 404

    # Another type links to it: removing both, it still cannot be deleted for good.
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
                    "label": "Visit",
                    "type": "lookup",
                    "lookup": {"target": "object", "objectKey": "site_visit"},
                },
            ],
            "primaryField": "serial",
        },
    )
    assert machine.status_code == 201, machine.text
    assert (await client.delete("/v1/custom-objects/machine", headers=h)).status_code == 204
    assert (await client.delete("/v1/custom-objects/site_visit", headers=h)).status_code == 204
    removed = {
        r["key"]: r
        for r in (await client.get("/v1/custom-objects/manage/removed", headers=h)).json()
    }
    assert removed["site_visit"]["linkedBy"] == ["Machines (removed)"]
    linked = await client.post(
        "/v1/custom-objects/site_visit/purge", headers=h, json={"confirm": "Site visits"}
    )
    assert linked.status_code == 409 and linked.json()["error"]["code"] == "object_in_use"

    # The machine type goes first; then the typed name must match.
    gone = await client.post(
        "/v1/custom-objects/machine/purge", headers=h, json={"confirm": "machines"}
    )
    assert gone.status_code == 200, gone.text
    wrong = await client.post(
        "/v1/custom-objects/site_visit/purge", headers=h, json={"confirm": "Site visit"}
    )
    assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "confirm_required"
    done = await client.post(
        "/v1/custom-objects/site_visit/purge", headers=h, json={"confirm": " Site  visits "}
    )
    assert done.status_code == 200 and done.json() == {"deletedRecords": 1}, done.text
    assert (await client.get("/v1/custom-objects/manage/removed", headers=h)).json() == []
    async with admin_engine.begin() as db:
        left = await db.scalar(
            text("SELECT count(*) FROM crm_custom_records WHERE tenant_id = :t"),
            {"t": owner.tenant_id},
        )
    assert left == 0

    events = (await client.get("/v1/audit/events?area=sales", headers=h)).json()["events"]
    actions = [e["action"] for e in events]
    assert "crm.custom_object.restored" in actions
    assert actions.count("crm.custom_object.deleted") == 2


async def test_deleting_a_lead_or_customer_clears_links(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    assert (
        await client.post("/v1/custom-objects", headers=h, json=VISIT_NEEDS_LEAD)
    ).status_code == 201
    assert (await client.post("/v1/custom-objects", headers=h, json=MACHINE)).status_code == 201
    asha = await _lead(client, h, "Asha", "9000005001")
    bina = await _lead(client, h, "Bina", "9000005002")
    visit = (
        await client.post(VISITS, headers=h, json={"values": {"place": "Pune", "lead": asha["id"]}})
    ).json()
    other = (
        await client.post(VISITS, headers=h, json={"values": {"place": "Goa", "lead": bina["id"]}})
    ).json()
    machine = (
        await client.post(
            "/v1/custom-objects/machine/records",
            headers=h,
            json={"values": {"serial": "M-1", "customer": asha["customerId"]}},
        )
    ).json()

    # Deleting the lead takes the link away; the visit needed it, so it waits for a new one.
    assert (await client.delete(f"/v1/leads/{asha['id']}", headers=h)).status_code == 204
    assert await _links(admin_engine, visit["id"]) == []
    got = (await client.get(f"{VISITS}/{visit['id']}", headers=h)).json()
    assert "lead" not in got["values"] and "lead" not in got["links"]
    assert got["attention"] == "The lead linked in Lead was deleted. Pick another one."
    # The next save must pick a lead, and then the note goes.
    again = await client.patch(
        f"{VISITS}/{visit['id']}", headers=h, json={"values": {"place": "Pune 2"}}
    )
    assert again.status_code == 422 and again.json()["error"]["code"] == "value_required"
    fixed = await client.patch(
        f"{VISITS}/{visit['id']}", headers=h, json={"values": {"lead": bina["id"]}}
    )
    assert fixed.status_code == 200 and fixed.json()["attention"] is None, fixed.text

    # The customer behind the deleted lead still exists, so the machine keeps its link.
    assert await _links(admin_engine, machine["id"]) == [
        ("customer", "customer", int(asha["customerId"]))
    ]

    # Bulk delete clears links too.
    bulk = await client.post("/v1/leads/bulk-delete", headers=h, json={"leadIds": [bina["id"]]})
    assert bulk.status_code == 200 and bulk.json()["affected"] == 1, bulk.text
    for rec in (visit, other):
        assert await _links(admin_engine, rec["id"]) == []
        assert (await client.get(f"{VISITS}/{rec['id']}", headers=h)).json()["attention"]


async def test_merging_customers_moves_links_to_the_kept_one(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    assert (await client.post("/v1/custom-objects", headers=h, json=MACHINE)).status_code == 201
    first = await client.post(
        "/v1/leads",
        headers={**h, "Idempotency-Key": "m1"},
        json={"name": "Ravi Shah", "phone": "9000006001", "company": "Shah Traders"},
    )
    second = await client.post(
        "/v1/leads",
        headers={**h, "Idempotency-Key": "m2"},
        json={"name": "ravi shah", "email": "ravi@shah.in", "company": "SHAH TRADERS"},
    )
    keep, lose = first.json()["customerId"], second.json()["customerId"]
    assert keep != lose
    machine = (
        await client.post(
            "/v1/custom-objects/machine/records",
            headers=h,
            json={"values": {"serial": "M-9", "customer": lose}},
        )
    ).json()
    groups = await _scan(client, owner, worker)
    assert len(groups) == 1
    merged = await client.post(
        f"/v1/duplicates/{groups[0]['id']}/merge", headers=h, json={"winnerId": keep}
    )
    assert merged.status_code == 200, merged.text
    assert await _links(admin_engine, machine["id"]) == [("customer", "customer", int(keep))]
    got = (
        await client.get(f"/v1/custom-objects/machine/records/{machine['id']}", headers=h)
    ).json()
    assert got["values"]["customer"] == keep and got["links"]["customer"]["visible"] is True
    related = (await client.get(f"/v1/custom-records/related/customer/{keep}", headers=h)).json()
    assert related[0]["total"] == 1


async def test_erasure_removes_links_to_the_person(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    assert (
        await client.post("/v1/custom-objects", headers=h, json=VISIT_NEEDS_LEAD)
    ).status_code == 201
    assert (await client.post("/v1/custom-objects", headers=h, json=MACHINE)).status_code == 201
    lead = await _lead(client, h, "Neha Rao", "9000007001")
    visit = (
        await client.post(VISITS, headers=h, json={"values": {"place": "Pune", "lead": lead["id"]}})
    ).json()
    machine = (
        await client.post(
            "/v1/custom-objects/machine/records",
            headers=h,
            json={"values": {"serial": "M-3", "customer": lead["customerId"]}},
        )
    ).json()
    request = await client.post(
        "/v1/privacy/requests",
        headers=h,
        json={
            "kind": "erasure",
            "requesterName": "Neha Rao",
            "requesterPhone": "9000007001",
            "contactId": lead["customerId"],
        },
    )
    assert request.status_code == 201, request.text
    rid = request.json()["id"]
    await client.patch(f"/v1/privacy/requests/{rid}", headers=h, json={"verified": True})
    preview = (await client.get(f"/v1/privacy/requests/{rid}/erasure-preview", headers=h)).json()
    items = {i["key"]: i for i in preview["items"]}
    assert items["custom_record_links"]["count"] == 2
    done = await client.post(
        f"/v1/privacy/requests/{rid}/erase", headers=h, json={"confirm": "ERASE"}
    )
    assert done.status_code == 200, done.text
    assert await _links(admin_engine, visit["id"]) == []
    assert await _links(admin_engine, machine["id"]) == []
    got = (await client.get(f"{VISITS}/{visit['id']}", headers=h)).json()
    assert "lead" not in got["values"] and got["attention"]


async def test_excel_export(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    assert (await client.post("/v1/custom-objects", headers=h, json=SITE_VISIT)).status_code == 201
    await client.post(VISITS, headers=h, json={"values": {"place": "Pune", "fee": "1500"}})
    got = await client.get(f"{VISITS}/export?format=xlsx", headers=h)
    assert got.status_code == 200, got.text
    assert got.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert got.headers["content-disposition"].endswith('.xlsx"')
    sheet = load_workbook(io.BytesIO(got.content)).active
    assert sheet is not None and sheet.title == "Site visits"
    rows = list(sheet.iter_rows(values_only=True))
    assert rows[0][0] == "Place" and rows[1][0] == "Pune"
    assert rows[1][list(rows[0]).index("Visit fee (₹)")] == 1500
    csv = await client.get(f"{VISITS}/export", headers=h)
    assert csv.headers["content-type"].startswith("text/csv")
    assert csv.headers["X-Export-Rows"] == "1" and "X-Export-Truncated" not in csv.headers
    # At the limit the file stops and says so.
    await client.post(VISITS, headers=h, json={"values": {"place": "Nashik"}})
    monkeypatch.setattr(custom_objects_router, "EXPORT_LIMIT", 1)
    cut = await client.get(f"{VISITS}/export", headers=h)
    assert cut.headers["X-Export-Rows"] == "1" and cut.headers["X-Export-Truncated"] == "1"
    assert len(cut.content.decode("utf-8-sig").splitlines()) == 2
    assert (await client.get(f"{VISITS}/export?format=pdf", headers=h)).status_code == 422


def _migration() -> Any:
    path = Path(__file__).parents[1] / "migrations/versions/0530_custom_record_links_tidy.py"
    spec = importlib.util.spec_from_file_location("m0530", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_migration_clears_links_left_dangling(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    assert (
        await client.post("/v1/custom-objects", headers=h, json=VISIT_NEEDS_LEAD)
    ).status_code == 201
    asha = await _lead(client, h, "Asha", "9000008001")
    bina = await _lead(client, h, "Bina", "9000008002")
    gone = (
        await client.post(VISITS, headers=h, json={"values": {"place": "A", "lead": asha["id"]}})
    ).json()
    kept = (
        await client.post(VISITS, headers=h, json={"values": {"place": "B", "lead": bina["id"]}})
    ).json()
    # A lead deleted before links were cleared, straight in the database.
    async with admin_engine.begin() as db:
        await db.execute(text("DELETE FROM leads WHERE id = :l"), {"l": int(asha["id"])})
    module = _migration()
    async with admin_engine.begin() as db:
        removed = await db.run_sync(lambda sync: module.clean(sync))
    assert removed == 1
    assert await _links(admin_engine, gone["id"]) == []
    assert await _links(admin_engine, kept["id"]) == [("lead", "lead", int(bina["id"]))]
    got = (await client.get(f"{VISITS}/{gone['id']}", headers=h)).json()
    assert "lead" not in got["values"]
    assert got["attention"] == "The lead linked in Lead was deleted. Pick another one."
    async with admin_engine.begin() as db:
        logged = await db.scalar(
            text(
                "SELECT details->>'links' FROM audit_log WHERE tenant_id = :t "
                "AND action = 'crm.custom_record.links_cleaned'"
            ),
            {"t": owner.tenant_id},
        )
    assert logged == "1"
