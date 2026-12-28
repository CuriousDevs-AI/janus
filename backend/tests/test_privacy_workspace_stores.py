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
from tests.test_finance_funds import LINE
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
                "changes": both(
                    id=("c-1", "c-2"),
                    projectId=("p-1", "p-2"),
                    description="Kavya Shahqa wants a lamp",
                    status="approved",
                    requestedBy="Owner",
                ),
                "versions": both(
                    id=("v-1", "v-2"),
                    projectId=("p-1", "p-2"),
                    note="Kavya Shahqa wants a lamp",
                    by="Owner",
                ),
                # The other customer has a change of the same words: her line keeps them.
                "trail": both(
                    id=("l-1", "l-2"),
                    by="Owner",
                    text=(
                        "Approved change for Shahqa kitchen: Kavya Shahqa wants a lamp",
                        "Approved change for Second kitchen: Kavya Shahqa wants a lamp",
                    ),
                ),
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
                "draws": both(
                    id=("d-1", "d-2"),
                    lineId="line-ops",
                    amount=1000,
                    note=("Project: Shahqa kitchen", "Project: Second kitchen"),
                    by="Owner",
                ),
                "trail": both(
                    id=("f-1", "f-2"),
                    by="Owner",
                    text=(
                        "Drew ₹1,000 from Ops for Project: Shahqa kitchen",
                        "Drew ₹1,000 from Ops for Project: Second kitchen",
                    ),
                ),
                "paymentReminders": both(
                    id=("pr-1", "pr-9"),
                    invoiceId=("i-1", "i-2"),
                    customerId=(hers, twins),
                    customer=(called, "Second Traders"),
                    note=(f"{called} pays on Friday", "Second Traders pays on Friday"),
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


def _split(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Her records and the other customer's by list, as `_stores` lays them out. By name, because
    PostgreSQL returns a jsonb object's keys in its own order."""
    lists = {name: v for name, v in data["state"].items() if isinstance(v, list)}
    return (
        {name: rows[0] for name, rows in lists.items()},
        {name: rows[1] for name, rows in lists.items() if len(rows) > 1},
    )


async def _project(client: httpx.AsyncClient, owner: Account, key: str, name: str) -> None:
    """A project whose every typed text names her, closed by the owner."""
    base = f"/v1/project-records/{key}"
    for url, body in (
        (
            "/v1/project-records",
            {
                "external_key": key,
                "name": name,
                "client": "Kavya Shahqa",
                "status": "active",
                "budget": "1000.00",
                "start_on": "2026-12-01",
                "end_on": "2027-01-31",
            },
        ),
        ("/v1/project-timelines", {"project_key": key, "name": name}),
        (f"/v1/project-timelines/{key}/entries", {"body": "Kavya asked for blue"}),
        (
            f"{base}/milestones",
            {"external_key": f"{key}-m", "name": "Fit Kavya's tiles", "due_on": "2026-12-31"},
        ),
        (f"{base}/milestones/{key}-m/status", {"status": "done"}),
        (
            f"{base}/tasks",
            {
                "external_key": f"{key}-t",
                "title": "Ring Kavya Shahqa on 90000 01101",
                "due_on": "2026-12-31",
            },
        ),
        (
            f"{base}/changes",
            {"description": "Kavya wants a lamp", "budget_change": "10", "day_change": 1},
        ),
        (
            f"{base}/hours",
            {
                "user_id": str(owner.user_id),
                "work_on": "2026-12-02",
                "hours": "2",
                "note": "At Kavya's",
            },
        ),
        (f"/v1/project-timelines/{key}/archive", {}),
    ):
        sent = await client.post(url, headers=owner.headers, json=body)
        assert sent.status_code in (200, 201), (url, sent.text)
    [channel] = [
        c
        for c in (await client.get("/v1/team/channels", headers=owner.headers)).json()
        if c["topic"] == f"Auto-created for project: {name}"
    ]
    said = await client.post(
        f"/v1/team/spaces/{channel['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": f"say-{key}"},
        json={"body": "Kavya rang"},
    )
    assert said.status_code == 201, said.text


async def _project_texts(
    client: httpx.AsyncClient, owner: Account, engine: AsyncEngine, key: str
) -> dict[str, Any]:
    async def get(path: str) -> Any:
        read = await client.get(f"/v1/{path}", headers=owner.headers)
        assert read.status_code == 200, (path, read.text)
        return read.json()

    async def kept(table: str, field: str) -> Any:
        row = await _sql(
            engine,
            f"SELECT x.{field} FROM {table} x JOIN projects p ON p.id = x.project_id"
            " WHERE p.tenant_id = :t AND p.external_key = :k",
            t=owner.tenant_id,
            k=key,
        )
        return row[0]

    [project] = [p for p in await get("project-records") if p["external_key"] == key]
    return {
        "project": [project["name"], project["client"]],
        "timeline": (await get(f"project-timelines/{key}"))["name"],
        "milestones": [m["name"] for m in await get(f"project-records/{key}/milestones")],
        "tasks": [t["title"] for t in await get(f"project-records/{key}/tasks")],
        "changes": await kept("project_change_requests", "description"),
        "hours": await kept("project_timesheets", "note"),
        "entries": [e["body"] for e in await get(f"project-timelines/{key}/entries")],
        "channel": [
            (c["name"], c["topic"], c["lastMessagePreview"])
            for c in await get("team/channels")
            if c["topic"].startswith("Auto-created for project") and project["name"] in c["topic"]
        ],
        "budget": [
            row[0]
            for row in (
                await _sql(
                    engine,
                    "SELECT string_agg(note, '|' ORDER BY id) FROM finance_budget_movements"
                    " WHERE tenant_id = :t AND note LIKE :n",
                    t=owner.tenant_id,
                    n=f"%{project['name']}",
                ),
            )
        ],
    }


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
    # A colleague who shares her first name closes the projects, and stays named for it.
    await _sql(admin_engine, "UPDATE users SET name = 'Kavya Menon' WHERE id = :u", u=owner.user_id)
    line = await client.post("/v1/finance/budget-lines", headers=owner.headers, json=LINE)
    assert line.status_code == 201, line.text
    for key, name in (("p-1", "Shahqa kitchen"), ("p-2", "Second kitchen")):
        await _project(client, owner, key, name)
        drawn = await client.post(
            "/v1/finance/budget-lines/line-ops/draws",
            headers={**owner.headers, "Idempotency-Key": f"draw-{key}"},
            json={"amount_paise": 100000, "note": f"Project: {name}", "booked_on": "2026-12-01"},
        )
        assert drawn.status_code == 201, drawn.text
    before = await _project_texts(client, owner, admin_engine, "p-2")
    old = _stores(str(hers), str(twins))
    for key, data in old.items():
        await _save(client, owner, key, data, 0)

    access = await _request(
        client, owner, "access", hers, verified=True, requesterEmail="kavya@example.in"
    )
    export = await client.get(f"/v1/privacy/requests/{access['id']}/export", headers=owner.headers)
    held = export.json()["data"]["workspaceRecords"]
    assert {"kept_in": "renewals", "customerName": "Kavya Shahqa"} in held and len(held) == 12

    counted = await _erase(client, owner, hers, "kavya@example.in")
    assert counted["workspace_records"] == 12 and counted["support_tickets"] == 1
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
    assert await _project_texts(client, owner, admin_engine, "p-1") == {
        "project": [f"{ERASED} kitchen", ERASED],
        "timeline": f"{ERASED} kitchen",
        "milestones": [f"Fit {ERASED}'s tiles"],
        "tasks": [f"Ring {ERASED} on {ERASED}"],
        "changes": f"{ERASED} wants a lamp",
        "hours": f"At {ERASED}'s",
        "channel": [
            ("erased-kitchen", f"Auto-created for project: {ERASED} kitchen", f"{ERASED} rang")
        ],
        "budget": [f"Project: {ERASED} kitchen"],
        "entries": [
            f"{ERASED} asked for blue",
            f"milestone: Fit {ERASED}'s tiles is done",
            "closed: Project closed by Kavya Menon",
        ],
    }
    assert await _project_texts(client, owner, admin_engine, "p-2") == before

    # A browser open since before sends its old copy again, with a change of its own.
    for key, data in old.items():
        stale = deepcopy(data)
        her_rows, other_rows = _split(stale)
        next(iter(other_rows.values()))["note"] = "changed since"
        if key == "janus.projects.v1":
            # It approves her change again: a new plan version and trail line, made from its copy.
            made = {"projectId": "p-1", "by": "Kavya Menon"}
            stale["state"]["versions"].append(
                {"id": "v-9", "note": "Kavya Shahqa wants a lamp", **made}
            )
            stale["state"]["trail"].append(
                {
                    "id": "l-9",
                    "by": "Kavya Menon",
                    "text": "Approved change for Shahqa kitchen: Kavya Shahqa wants a lamp",
                }
            )
        if key == CRM:
            her_rows["tickets"]["status"] = "resolved"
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
        if key == "janus.projects.v1":
            new = sorted(
                (r for rows in read["data"]["state"].values() for r in rows if r["id"][-1] == "9"),
                key=lambda r: r["id"],
            )
            assert new == [
                {
                    "id": "l-9",
                    "by": "Kavya Menon",
                    "text": f"Approved change for {ERASED} kitchen: {ERASED} wants a lamp",
                },
                {
                    "id": "v-9",
                    "note": f"{ERASED} wants a lamp",
                    "projectId": "p-1",
                    "by": "Kavya Menon",
                },
            ]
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


def test_what_a_stale_save_still_says_about_her_is_not_written_anew() -> None:
    stored = {
        "state": {
            "customers": [{"id": "cm-1", "contactName": ERASED, "contactPhone": ERASED}],
            "trail": [{"id": "t-1", "by": "Owner", "text": "Added Ravi Kumarqa"}],
        }
    }
    sent = deepcopy(stored)
    sent["state"]["customers"][0] |= {"contactName": "Kavya Shahqa", "contactPhone": "90000 01101"}
    sent["state"]["trail"] += [
        {"id": "t-2", "by": "Kavya Menon", "text": "Rang Kavya Shahqa on +91 90000-01101"},
        {"id": "t-3", "by": "Owner", "text": "Rang Ravi Kumarqa"},
    ]
    kept = keep_erased("janus.finance.v1", stored, sent)["state"]
    assert kept["customers"] == stored["state"]["customers"]
    assert kept["trail"] == [
        stored["state"]["trail"][0],
        # A colleague's name is who did it, and stays.
        {"id": "t-2", "by": "Kavya Menon", "text": f"Rang {ERASED} on {ERASED}"},
        {"id": "t-3", "by": "Owner", "text": "Rang Ravi Kumarqa"},
    ]
    # A save that sends nothing erased changes nothing.
    assert keep_erased("janus.finance.v1", sent, deepcopy(sent)) == sent
