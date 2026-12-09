"""Documents and notes on CRM records (audit of 30 Nov 2026, items 1 and 6).

Links on a lead, deal or customer are crm_attachments rows under the record's access rules, not a
company-wide browser store; the links saved in that store move over (migration 0182). Notes are
one store (crm_activities, kind 'note'), and each shows on the lead, its deal and its customer
(migration 0183 copies the old lead and customer notes).
"""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import signup
from tests.test_crm_security import Crew, clear_company_lists  # noqa: F401
from tests.test_crm_security import crew as crew  # noqa: F401  (fixture)

VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"


def _migration(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------


async def test_a_link_follows_its_record(crew: Crew) -> None:
    c = crew.client
    rohans = await crew.lead(crew.rohan, "doc1", "9800020001")
    lead, contact = rohans["id"], rohans["customerId"]
    link = {
        "title": "Signed proposal",
        "url": "https://drive.google.com/file/d/abc123/view",
        "note": "Version 2, valid till March",
        "category": "Proposal",
    }
    added = await c.post(f"/v1/attachments/lead/{lead}/links", headers=crew.rohan, json=link)
    assert added.status_code == 201, added.text
    body = added.json()
    assert body["kind"] == "link" and body["url"] == link["url"]
    assert body["filename"] == "Signed proposal" and body["category"] == "Proposal"
    assert body["note"] == "Version 2, valid till March"
    assert body["uploadedBy"] == crew.ids["rohan"]

    # Files and links come back in one list, each saying what it is.
    await c.post(
        f"/v1/attachments/lead/{lead}",
        headers=crew.rohan,
        files={"file": ("price.txt", b"price sheet", "text/plain")},
    )
    listed = (await c.get(f"/v1/attachments/lead/{lead}", headers=crew.rohan)).json()
    assert sorted(item["kind"] for item in listed) == ["file", "link"]
    assert next(i for i in listed if i["kind"] == "link")["uploadedByName"] == "Member"

    # The same link twice on one record is refused; a URL must be a web link.
    again = await c.post(f"/v1/attachments/lead/{lead}/links", headers=crew.rohan, json=link)
    assert again.status_code == 409
    bad = await c.post(
        f"/v1/attachments/lead/{lead}/links",
        headers=crew.rohan,
        json={"title": "Price list", "url": "javascript:alert(1)"},
    )
    assert bad.status_code == 422

    # Another rep neither sees nor adds links on Rohan's lead or his customer.
    for url in (f"/v1/attachments/lead/{lead}", f"/v1/attachments/contact/{contact}"):
        assert (await c.get(url, headers=crew.priya)).status_code == 404
        sneak = await c.post(
            f"{url}/links",
            headers=crew.priya,
            json={"title": "Not mine", "url": "https://example.com/x"},
        )
        assert sneak.status_code == 404
    assert (await c.delete(f"/v1/attachments/{body['id']}", headers=crew.priya)).status_code == 404

    # A link has no file to download; the screen opens its URL.
    file = await c.get(f"/v1/attachments/{body['id']}/file", headers=crew.rohan)
    assert file.status_code == 404

    # The owner sees it, and Rohan can take it off again.
    seen = (await c.get(f"/v1/attachments/lead/{lead}", headers=crew.owner.headers)).json()
    assert any(i["id"] == body["id"] for i in seen)
    gone = await c.delete(f"/v1/attachments/{body['id']}", headers=crew.rohan)
    assert gone.status_code == 204
    left = (await c.get(f"/v1/attachments/lead/{lead}", headers=crew.rohan)).json()
    assert [i["kind"] for i in left] == ["file"]


def test_store_split_moves_only_crm_links() -> None:
    m = _migration("0182_crm_document_links")
    data = {
        "state": {
            "documents": [
                {
                    "id": "doc-1",
                    "recordKind": "lead",
                    "recordId": "12",
                    "name": "Proposal v2",
                    "kind": "Proposal",
                    "link": "https://drive.example.com/p",
                    "notes": " v2 ",
                    "addedBy": "Asha Rao",
                    "date": "2026-10-03",
                },
                {
                    "id": "doc-2",
                    "recordKind": "customer",
                    "recordId": "7",
                    "name": "GST cert",
                    "kind": "Other",
                    "link": "",
                    "notes": "",
                    "addedBy": "CRM",
                    "date": "2026-10-04",
                },
                {
                    "id": "doc-3",
                    "recordKind": "invoice",
                    "recordId": "INV-1",
                    "name": "Copy",
                    "kind": "Invoice copy",
                    "link": "https://x.example.com",
                    "notes": "",
                    "addedBy": "A",
                    "date": "2026-10-05",
                },
                {"id": "doc-4", "recordKind": "deal", "recordId": "demo-3", "name": "Bad id"},
                {
                    "id": "doc-5",
                    "recordKind": "deal",
                    "recordId": "5",
                    "name": "Bad link",
                    "link": "ftp://old",
                },
                "not a document",
            ]
        },
        "version": 0,
    }
    moves, kept = m.split_documents(data)
    assert [(x["entity_type"], x["entity_id"], x["title"]) for x in moves] == [
        ("lead", 12, "Proposal v2"),
        ("contact", 7, "GST cert"),
    ]
    first = moves[0]
    assert first["url"] == "https://drive.example.com/p" and first["note"] == "v2"
    assert first["category"] == "Proposal" and first["added_by"] == "Asha Rao"
    assert first["added_at"].isoformat() == "2026-10-03T12:00:00+05:30"
    assert moves[1]["url"] is None  # a document named without a link keeps its name and note
    # Finance's entry, and CRM entries that cannot be placed, stay in the store untouched.
    assert [d["id"] if isinstance(d, dict) else d for d in kept] == [
        "doc-3",
        "doc-4",
        "doc-5",
        "not a document",
    ]
    rebuilt = m.with_documents(data, kept)
    assert rebuilt["version"] == 1 and rebuilt["state"]["documents"] == kept
    assert m.split_documents({"state": {}}) == ([], [])
    assert m.split_documents(None) == ([], [])


async def test_store_links_move_to_their_records(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = (
        await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": "store-1"},
            json={"name": "Store Buyer", "phone": "9800020011"},
        )
    ).json()
    me = (await client.get("/v1/me", headers=owner.headers)).json()["user"]
    store = {
        "state": {
            "documents": [
                {
                    "id": "d1",
                    "recordKind": "lead",
                    "recordId": lead["id"],
                    "name": "Brochure",
                    "kind": "Presentation",
                    "link": "https://example.com/brochure.pdf",
                    "notes": "Shared on WhatsApp",
                    "addedBy": me["name"],
                    "date": "2026-11-01",
                },
                {
                    "id": "d2",
                    "recordKind": "lead",
                    "recordId": "999999",
                    "name": "Gone lead",
                    "kind": "Other",
                    "link": "https://example.com/gone",
                    "notes": "",
                    "addedBy": "X",
                    "date": "2026-11-01",
                },
                {
                    "id": "d3",
                    "recordKind": "dispatch",
                    "recordId": "DC-9",
                    "name": "Challan",
                    "kind": "Delivery challan",
                    "link": "",
                    "notes": "",
                    "addedBy": "X",
                    "date": "2026-11-01",
                },
            ]
        },
        "version": 0,
    }
    m = _migration("0182_crm_document_links")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO workspace_state (tenant_id, store_key, data, version, updated_by) "
                "VALUES (:t, :k, CAST(:d AS jsonb), 3, :u)"
            ),
            {"t": owner.tenant_id, "k": m.STORE_KEY, "d": json.dumps(store), "u": int(me["id"])},
        )
        await conn.run_sync(m.move_store_links)
        await conn.run_sync(m.move_store_links)  # a second run adds nothing
        left: Any = (
            await conn.execute(
                text("SELECT data, version FROM workspace_state WHERE tenant_id = :t"),
                {"t": owner.tenant_id},
            )
        ).one()
    assert [d["id"] for d in left.data["state"]["documents"]] == ["d2", "d3"]
    assert left.version == 4

    listed = (await client.get(f"/v1/attachments/lead/{lead['id']}", headers=owner.headers)).json()
    assert len(listed) == 1
    moved = listed[0]
    assert moved["kind"] == "link" and moved["url"] == "https://example.com/brochure.pdf"
    assert moved["filename"] == "Brochure" and moved["note"] == "Shared on WhatsApp"
    assert moved["uploadedBy"] == me["id"]
    assert moved["createdAt"].startswith("2026-11-01")


# ---------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------


async def _lead_with_deal(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    lead = (
        await client.post(
            "/v1/leads",
            headers={**headers, "Idempotency-Key": "notes-1"},
            json={"name": "Kapoor Traders", "phone": "9800020021"},
        )
    ).json()
    return dict(lead)


async def test_every_note_shows_on_the_lead_its_deal_and_its_customer(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    lead = await _lead_with_deal(client, h)
    lead_id, contact_id = lead["id"], lead["customerId"]

    # A follow-up on the lead before any deal exists.
    early = await client.post(
        f"/v1/leads/{lead_id}/notes",
        headers=h,
        json={"body": "Asked for samples of the blue cartons", "nextFollowUpOn": "2030-01-10"},
    )
    assert early.status_code == 201, early.text
    assert early.json()["about"] == "lead"
    deal = await client.post(
        f"/v1/leads/{lead_id}/deal", headers=h, json={"name": "Cartons", "amount": "50000"}
    )
    assert deal.status_code == 200, deal.text
    deal_id = deal.json()["id"]

    # A note on the deal (the deal screen logs it as an activity), and one on the customer.
    on_deal = await client.post(
        "/v1/activities",
        headers=h,
        json={
            "kind": "note",
            "subject": "Follow-up note",
            "description": "Wants 30 day credit on the deal",
            "dealId": deal_id,
            "contactId": contact_id,
            "dueAt": "2030-02-01T09:00:00+05:30",
            "outcome": "follow_up",
        },
    )
    assert on_deal.status_code == 201, on_deal.text
    on_customer = await client.post(
        f"/v1/contacts/{contact_id}/notes", headers=h, json={"body": "Pays on the 20th"}
    )
    assert on_customer.status_code == 201
    later = await client.post(
        f"/v1/leads/{lead_id}/notes", headers=h, json={"body": "Sent the revised quote"}
    )
    assert later.status_code == 201

    everything = {
        "Asked for samples of the blue cartons",
        "Wants 30 day credit on the deal",
        "Pays on the 20th",
        "Sent the revised quote",
    }
    for url in (
        f"/v1/leads/{lead_id}/notes",
        f"/v1/deals/{deal_id}/notes",
        f"/v1/contacts/{contact_id}/notes",
    ):
        got = await client.get(url, headers=h)
        assert got.status_code == 200, (url, got.text)
        assert {n["body"] for n in got.json()} == everything, url
    lead_notes = (await client.get(f"/v1/leads/{lead_id}/notes", headers=h)).json()
    assert lead_notes[0]["body"] == "Sent the revised quote"  # newest first
    by_body = {n["body"]: n for n in lead_notes}
    assert by_body["Asked for samples of the blue cartons"]["nextFollowUpOn"] == "2030-01-10"
    assert by_body["Wants 30 day credit on the deal"]["nextFollowUpOn"] == "2030-02-01"
    assert by_body["Wants 30 day credit on the deal"]["about"] == "deal"
    assert by_body["Pays on the 20th"]["about"] == "customer"
    assert by_body["Sent the revised quote"]["author"] == "Owner"

    # The customer page: its own note, the lead's and deal's notes, and no note twice.
    detail = (await client.get(f"/v1/contacts/{contact_id}/detail", headers=h)).json()
    assert [n["body"] for n in detail["notes"]] == ["Pays on the 20th"]
    assert {n["body"] for n in detail["leadNotes"]} == everything - {"Pays on the 20th"}
    assert all(n["leadId"] == lead_id for n in detail["leadNotes"])
    assert all(a["kind"] != "note" for a in detail["activities"])

    # Lead search finds the lead by any of its notes, the deal's included.
    found = (await client.get("/v1/leads?q=30+day+credit", headers=h)).json()
    assert [r["id"] for r in found] == [lead_id]
    found = (await client.get("/v1/leads?q=blue+cartons", headers=h)).json()
    assert [r["id"] for r in found] == [lead_id]

    # Paging: the second page carries on after the first page's last note.
    page1 = (await client.get(f"/v1/leads/{lead_id}/notes?limit=2", headers=h)).json()
    page2 = (
        await client.get(f"/v1/leads/{lead_id}/notes?limit=2&after_id={page1[-1]['id']}", headers=h)
    ).json()
    assert {n["id"] for n in page1}.isdisjoint({n["id"] for n in page2})
    assert len(page1) + len(page2) == 4


async def test_notes_follow_record_access(crew: Crew) -> None:
    c = crew.client
    rohans = await crew.lead(crew.rohan, "n1", "9800020031")
    written = await c.post(
        f"/v1/leads/{rohans['id']}/notes", headers=crew.rohan, json={"body": "Call after Diwali"}
    )
    assert written.status_code == 201
    for url in (f"/v1/leads/{rohans['id']}/notes", f"/v1/contacts/{rohans['customerId']}/notes"):
        assert (await c.get(url, headers=crew.priya)).status_code == 404
        mine = (await c.get(url, headers=crew.rohan)).json()
        assert [n["body"] for n in mine] == ["Call after Diwali"]


async def test_old_lead_and_customer_notes_are_copied_once(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = (
        await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": "old-1"},
            json={"name": "Old Notes", "phone": "9800020041"},
        )
    ).json()
    me = int((await client.get("/v1/me", headers=owner.headers)).json()["user"]["id"])
    m = _migration("0183_one_notes_store")
    params = {"t": owner.tenant_id, "l": int(lead["id"]), "c": int(lead["customerId"]), "u": me}
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO lead_notes (tenant_id, lead_id, author_id, body, next_follow_up_on, "
                "created_at) VALUES (:t, :l, :u, 'Old follow-up', '2026-12-05', "
                "'2026-09-01T10:00:00+05:30')"
            ),
            params,
        )
        await conn.execute(
            text(
                "INSERT INTO customer_notes (tenant_id, contact_id, author_id, body, created_at) "
                "VALUES (:t, :c, :u, 'Old customer note', '2026-08-01T10:00:00+05:30')"
            ),
            params,
        )

        def copy(sync_conn: Any) -> None:
            m.copy_notes(lambda sql: sync_conn.execute(text(sql)))

        await conn.run_sync(copy)
        await conn.run_sync(copy)  # a second run copies nothing twice
    notes = (await client.get(f"/v1/leads/{lead['id']}/notes", headers=owner.headers)).json()
    assert [(n["body"], n["about"]) for n in notes] == [
        ("Old follow-up", "lead"),
        ("Old customer note", "customer"),
    ]
    assert notes[0]["author"] == "Owner" and notes[0]["nextFollowUpOn"] == "2026-12-05"
    assert notes[0]["createdAt"].startswith("2026-09-01")
    contact = (
        await client.get(f"/v1/contacts/{lead['customerId']}/notes", headers=owner.headers)
    ).json()
    assert len(contact) == 2
