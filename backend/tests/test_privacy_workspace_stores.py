"""An erasure reaches the copies the screens keep in the workspace stores, and stays."""

import json
from copy import deepcopy
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.core.person import ERASED, Person
from janus_api.state.privacy import keep_erased
from tests.conftest import Mailbox
from tests.helpers import Account, signup
from tests.test_privacy_dpdp import _contact_id, _lead, _request, _sql

CRM = "janus.crm-records.v1"


def _hers(text: str) -> bool:
    return any(part in text.lower() for part in ("shahqa", "kavya", "01101"))


def _stores(hers: str, twins: str) -> dict[str, dict[str, Any]]:
    """Each store as a browser saves it: one record of hers, then the same of the customer who
    shares her name."""

    def both(**fields: Any) -> list[dict[str, Any]]:
        """`fields` for both; a pair is (hers, the other's)."""
        return [{k: v[n] if isinstance(v, tuple) else v for k, v in fields.items()} for n in (0, 1)]

    called = "Kavya Shahqa"
    return {
        CRM: {
            "version": 1,
            "state": {
                "tickets": both(
                    id=("k-1", "t-1"),
                    number=("#1001", "#1002"),
                    customerId=(hers, twins),
                    conversationId=("c-1", "c-2"),
                    subject="Kavya's lamp is broken",
                    description="Kavya Shahqa says call 90000 01101",
                    status="open",
                    actions=[],
                ),
                "conversations": both(
                    id=("c-1", "c-2"),
                    customerId=(hers, twins),
                    subject="Kavya's lamp is broken",
                    lastMessagePreview="Kavya Shahqa says call 90000 01101",
                ),
                "messages": both(
                    id=("m-1", "m-2"),
                    conversationId=("c-1", "c-2"),
                    content="Kavya here",
                    attachments=[{"name": "kavya.pdf", "size": "1 KB"}],
                ),
                "activities": both(
                    id=("a-1", "a-2"),
                    customerId=(hers, twins),
                    relatedId=("k-1", "t-1"),
                    title="Ticket opened — Kavya's lamp is broken",
                ),
            },
        },
        "janus.renewals.v1": {
            "version": 0,
            "state": {
                "renewals": both(
                    id=("r-1", "r-2"),
                    customerId=(hers, twins),
                    customerName=called,
                    contractEnd="2027-03-31",
                    value=1000,
                )
            },
        },
        "janus.feedback.v1": {
            "version": 0,
            "state": {
                "feedback": both(
                    id=("f-1", "f-2"), ticketId=("k-1", "t-1"), rating=2, comment="Kavya was upset"
                )
            },
        },
        "janus.projects.v1": {
            "version": 0,
            "state": {
                "projects": both(
                    id=("p-1", "p-2"),
                    customerId=(hers, twins),
                    name=("Shahqa kitchen", "Second kitchen"),
                    client=called,
                    owner="Owner",
                ),
                "tasks": both(id=("k1", "k2"), projectId=("p-1", "p-2"), title="Ring Kavya"),
                "trail": [{"id": "l-1", "by": "Owner", "text": "Created project Shahqa kitchen"}],
            },
        },
        "janus.finance.v1": {
            "version": 0,
            "state": {
                "customers": both(
                    id=("cm-1", "cm-2"),
                    name=(called, "Second Traders"),
                    company="",
                    contactName=called,
                    contactEmail=("kavya@example.in", "second@example.in"),
                    contactPhone=("90000 01101", "90000 01102"),
                    address="12 Lake Road",
                ),
                "openingCash": 5000,
            },
        },
    }


async def _read(client: httpx.AsyncClient, owner: Account, key: str) -> dict[str, Any]:
    read = await client.get(f"/v1/workspace-state/{key}", headers=owner.headers)
    assert read.status_code == 200, read.text
    return dict(read.json())


async def _save(
    client: httpx.AsyncClient, owner: Account, key: str, data: dict[str, Any], version: int
) -> dict[str, Any]:
    saved = await client.put(
        f"/v1/workspace-state/{key}",
        headers=owner.headers,
        json={"data": data, "expected_version": version},
    )
    assert saved.status_code == 200, saved.text
    return dict(saved.json())


async def _erase(
    client: httpx.AsyncClient, owner: Account, contact: int, email: str
) -> dict[str, int]:
    """Erases the customer; returns what the preview counted."""
    made = await _request(client, owner, "erasure", contact, verified=True, requesterEmail=email)
    url = f"/v1/privacy/requests/{made['id']}"
    preview = await client.get(f"{url}/erasure-preview", headers=owner.headers)
    assert preview.status_code == 200, preview.text
    done = await client.post(f"{url}/erase", headers=owner.headers, json={"confirm": "ERASE"})
    assert done.status_code == 200 and done.json()["status"] == "completed", done.text
    return {item["key"]: item["count"] for item in preview.json()["items"]}


def _split(data: dict[str, Any]) -> tuple[list[Any], list[Any]]:
    """Her records and the other customer's, as `_stores` lays them out."""
    lists = [v for v in data["state"].values() if isinstance(v, list)]
    return [rows[0] for rows in lists], [rows[1] for rows in lists if len(rows) > 1]


async def test_an_erasure_clears_the_screens_saved_copies_and_an_open_browser_cannot_undo_it(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    hers, twins = [
        await _contact_id(
            admin_engine, (await _lead(client, owner, "Kavya Shahqa", phone, email))["id"]
        )
        for phone, email in (
            ("9000001101", "kavya@example.in"),
            ("9000001102", "second@example.in"),
        )
    ]
    ticket = {"subject": "Kavya's lamp is broken", "priority": "low"}
    for key, contact in (("k-1", hers), ("t-1", twins)):
        booked = await client.post(
            "/v1/support/tickets",
            headers=owner.headers,
            json={**ticket, "external_key": key, "contact_id": str(contact)},
        )
        assert booked.status_code == 201, booked.text
    project = await client.post(
        "/v1/project-records",
        headers=owner.headers,
        json={
            "external_key": "p-1",
            "name": "Shahqa kitchen",
            "client": "Kavya Shahqa",
            "status": "active",
            "budget": "1000.00",
            "start_on": "2026-12-01",
            "end_on": "2027-01-31",
        },
    )
    assert project.status_code == 201, project.text
    old = _stores(str(hers), str(twins))
    for key, data in old.items():
        await _save(client, owner, key, data, 0)

    access = await _request(
        client, owner, "access", hers, verified=True, requesterEmail="kavya@example.in"
    )
    export = await client.get(f"/v1/privacy/requests/{access['id']}/export", headers=owner.headers)
    held = export.json()["data"]["workspaceRecords"]
    assert {"kept_in": "renewals", "customerName": "Kavya Shahqa"} in held and len(held) == 9

    counted = await _erase(client, owner, hers, "kavya@example.in")
    assert counted["workspace_records"] == 9 and counted["support_tickets"] == 1
    cleared = {key: await _read(client, owner, key) for key in old}
    for key, now in cleared.items():
        her_rows, other_rows = _split(now["data"])
        assert not _hers(json.dumps(her_rows)), (key, her_rows)
        # The other Kavya Shahqa keeps every word.
        assert other_rows == _split(old[key])[1], key
        assert now["version"] == 2, key
    tickets = cleared[CRM]["data"]["state"]["tickets"]
    assert tickets[0]["subject"] == f"{ERASED}'s lamp is broken"
    assert tickets[0]["status"] == "open" and tickets[0]["number"] == "#1001"
    assert cleared["janus.finance.v1"]["data"]["state"]["openingCash"] == 5000
    records = (await client.get("/v1/project-records", headers=owner.headers)).json()
    assert [(r["name"], r["client"]) for r in records] == [(f"{ERASED} kitchen", ERASED)]

    # A browser open since before sends its old copy again, with a change of its own.
    for key, data in old.items():
        stale = deepcopy(data)
        her_rows, other_rows = _split(stale)
        other_rows[0]["note"] = "changed since"
        if key == CRM:
            her_rows[0]["status"] = "resolved"
            stale["state"]["activities"].append(
                {"id": "a-9", "customerId": str(hers), "title": "Called Kavya Shahqa"}
            )
        late = await client.put(
            f"/v1/workspace-state/{key}",
            headers=owner.headers,
            json={"data": stale, "expected_version": 1},
        )
        assert late.status_code == 409
        answered = await _save(client, owner, key, stale, 2)
        read = await _read(client, owner, key)
        assert read["data"] == answered["data"], key
        assert not _hers(json.dumps(_split(read["data"])[0])), key
        assert _split(read["data"])[1] == other_rows, key
    lists = (await _read(client, owner, CRM))["data"]["state"]
    assert lists["tickets"][0]["status"] == "resolved"
    assert lists["messages"][0]["attachments"] == []
    assert lists["activities"][2]["title"] == ERASED

    # Nor can it book a ticket for her again; the other customer's still goes in.
    again = {**ticket, "external_key": "k-2", "customer": "Kavya Shahqa"}
    refused = await client.post(
        "/v1/support/tickets", headers=owner.headers, json={**again, "contact_id": str(hers)}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "customer_erased"
    booked = await client.post(
        "/v1/support/tickets", headers=owner.headers, json={**again, "contact_id": str(twins)}
    )
    assert booked.status_code == 201, booked.text


async def test_a_copy_an_earlier_erasure_missed_is_not_shown(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Kavya Shahqa", "9000001101", "kavya@example.in")
    hers = await _contact_id(admin_engine, lead["id"])
    await _erase(client, owner, hers, "kavya@example.in")
    data = _stores(str(hers), "0")[CRM]
    await _sql(
        admin_engine,
        "INSERT INTO workspace_state (tenant_id, store_key, data, version, updated_by)"
        " SELECT :t, :k, CAST(:d AS jsonb), 5, user_id FROM memberships WHERE tenant_id = :t",
        t=owner.tenant_id,
        k=CRM,
        d=json.dumps(data),
    )
    read = await _read(client, owner, CRM)
    her_rows, other_rows = _split(read["data"])
    assert read["version"] == 5 and not _hers(json.dumps(her_rows))
    assert other_rows == _split(data)[1]


async def test_a_ticket_is_found_by_a_phone_typed_any_way(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Kavya Shahqa", "9000001101", "kavya@example.in")
    hers = await _contact_id(admin_engine, lead["id"])
    await _lead(client, owner, "Ravi Kumarqa", "9000001102", "ravi@example.in")
    typed = ["90000 01101", "09000001101", "+91 90000-01101", "919000001101", "90000 01102"]
    for n, customer in enumerate(typed):
        booked = await client.post(
            "/v1/support/tickets",
            headers=owner.headers,
            json={
                "external_key": f"p-{n}",
                "customer": customer,
                "subject": f"Call {customer}",
                "priority": "low",
            },
        )
        assert booked.status_code == 201, booked.text
        assert (booked.json()["contact_id"] == str(hers)) is (n < 4), customer
    # On file from before such a phone was linked: only the typed text says whose they are.
    await _sql(
        admin_engine,
        "UPDATE support_tickets SET contact_id = NULL WHERE tenant_id = :t",
        t=owner.tenant_id,
    )
    counted = await _erase(client, owner, hers, "kavya@example.in")
    assert counted["support_tickets"] == 4
    listed = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    rows = {t["external_key"]: (t["customer"], t["subject"]) for t in listed}
    assert [rows[f"p-{n}"] for n in range(4)] == [(None, f"Call {ERASED}")] * 4
    assert rows["p-4"] == ("90000 01102", "Call 90000 01102")


def test_the_person_is_taken_out_of_text_however_they_are_written() -> None:
    person = Person(
        id=1,
        ids=frozenset({1, 2}),
        names=("Meenal Kumarqa", "Meenal Kumaarqa"),
        emails=("mkumaar@example.com",),
        phones=("+919000001109", "+14155550101"),
        shared=frozenset({"meenal kumarqa"}),
    )
    for text, expected in (
        (
            "For Meenal Kumaarqa, 9000001109 or MKUMAAR@example.com",
            f"For {ERASED}, {ERASED} or {ERASED}",
        ),
        ("Kumaarqa rang 09000001109", f"{ERASED} rang {ERASED}"),
        ("+91 90000-01109, +14155550101", f"{ERASED}, {ERASED}"),
        ("Order 19000001109 for Kumar", "Order 19000001109 for Kumar"),
    ):
        assert person.scrub(text) == expected
    assert person.only("meenal kumaarqa") and person.only("90000 01109")
    assert not person.only("Meenal Kumarqa") and not person.only("Ravi") and not person.only(None)


def test_what_was_erased_stays_erased_whatever_a_save_sends() -> None:
    stored = {
        "state": {
            "tickets": [
                {"id": "1", "description": ERASED, "subject": f"{ERASED} lamp", "handoff": None},
                {"id": "2", "description": "Mine", "subject": "Fan"},
            ]
        }
    }
    sent = {
        "state": {
            "tickets": [
                {"id": "2", "description": "Edited", "subject": "Fan"},
                {"id": "1", "description": "Hers", "subject": "Her lamp", "handoff": {"a": "Hers"}},
                {"id": "3", "description": "New", "subject": "New"},
            ]
        }
    }
    rows = keep_erased(CRM, stored, deepcopy(sent))["state"]["tickets"]
    assert rows[1] == stored["state"]["tickets"][0]
    assert [rows[0], rows[2]] == [sent["state"]["tickets"][0], sent["state"]["tickets"][2]]
