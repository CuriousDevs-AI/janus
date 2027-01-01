import asyncio
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


def _key(value: str) -> dict[str, str]:
    return {"Idempotency-Key": value}


async def test_a_typed_in_lead_is_owned_by_its_author_and_listed(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    body = {
        "name": "Asha Traders",
        "company": "Asha Traders Pvt Ltd",
        "phone": "9876543210",
        "email": "asha@example.com",
        "requirement": "Bulk order of 40 cartons",
        "source": "manual",
    }
    created = await client.post("/v1/leads", headers={**owner.headers, **_key("lead-1")}, json=body)
    assert created.status_code == 201, created.text
    lead = created.json()
    assert lead["source"] == "manual" and lead["ownerId"] is not None
    assert lead["contactName"] == "Asha Traders" and lead["email"] == "asha@example.com"

    listed = (await client.get("/v1/leads", headers=owner.headers)).json()
    assert [item["id"] for item in listed] == [lead["id"]]


async def test_a_retry_with_the_same_key_returns_the_same_lead(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    body = {"name": "Ravi", "phone": "9123456780"}
    first = await client.post("/v1/leads", headers={**owner.headers, **_key("retry-1")}, json=body)
    again = await client.post("/v1/leads", headers={**owner.headers, **_key("retry-1")}, json=body)
    assert first.status_code == 201 and again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    listed = (await client.get("/v1/leads", headers=owner.headers)).json()
    assert len(listed) == 1


async def test_saves_at_once_behave_like_saves_one_after_another(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)

    async def add(key: str, phone: str) -> httpx.Response:
        return await client.post(
            "/v1/leads",
            headers={**owner.headers, **_key(key)},
            json={"name": "Ravi Parallel", "phone": phone},
        )

    # Five different saves of the same person: one lead, the rest asked "add anyway?".
    five = await asyncio.gather(*(add(f"par-{n}", "9811100001") for n in range(5)))
    assert sorted(r.status_code for r in five) == [201, 409, 409, 409, 409], [r.text for r in five]
    assert {r.json()["error"]["code"] for r in five if r.status_code == 409} == {
        "duplicate_contact_leads"
    }
    # The same save sent three times at once: one lead, the retries are given it.
    three = await asyncio.gather(*(add("same-key", "9811100002") for _ in range(3)))
    assert sorted(r.status_code for r in three) == [200, 200, 201], [r.text for r in three]
    assert len({r.json()["id"] for r in three}) == 1
    async with admin_engine.connect() as db:
        counts = (
            await db.execute(
                text(
                    "SELECT c.phone_e164, count(*) FROM leads l"
                    " JOIN contacts c ON c.id = l.contact_id"
                    " WHERE c.phone_e164 IN ('+919811100001', '+919811100002') GROUP BY 1"
                )
            )
        ).all()
    assert sorted(n for _, n in counts) == [1, 1]


async def test_a_key_makes_one_note_task_or_lead_and_is_not_reused_for_another(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    lead = await client.post(
        "/v1/leads", headers={**h, **_key("lead-k")}, json={"name": "Keyed", "phone": "9811100003"}
    )
    assert lead.status_code == 201
    lead_id = lead.json()["id"]
    other = await client.post(
        "/v1/leads", headers={**h, **_key("lead-k")}, json={"name": "Other", "phone": "9811100004"}
    )
    assert other.status_code == 422 and other.json()["error"]["code"] == "idempotency_key_reused"

    note = {"body": "Asked for the rate card"}
    notes = f"/v1/leads/{lead_id}/notes"
    at_once = await asyncio.gather(
        *(client.post(notes, headers={**h, **_key("note-k")}, json=note) for _ in range(2))
    )
    assert sorted(r.status_code for r in at_once) == [200, 201], [r.text for r in at_once]
    again = await client.post(notes, headers={**h, **_key("note-k")}, json=note)
    assert again.status_code == 200 and again.json()["id"] == at_once[0].json()["id"]
    assert again.json()["body"] == "Asked for the rate card"
    changed = await client.post(notes, headers={**h, **_key("note-k")}, json={"body": "Else"})
    assert changed.status_code == 422

    task = {"kind": "task", "subject": "Send the rate card", "leadId": lead_id}
    first = await client.post("/v1/activities", headers={**h, **_key("task-k")}, json=task)
    second = await client.post("/v1/activities", headers={**h, **_key("task-k")}, json=task)
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"]
    reused = await client.post(
        "/v1/activities", headers={**h, **_key("task-k")}, json={**task, "subject": "Other"}
    )
    assert reused.status_code == 422
    # Without a key (the web app's own forms), each save is its own note.
    plain = [await client.post(notes, headers=h, json=note) for _ in range(2)]
    assert [r.status_code for r in plain] == [201, 201]
    listed = (await client.get(notes, headers=h)).json()
    assert sum(1 for n in listed if n["body"] == "Asked for the rate card") == 3


async def test_a_lead_needs_a_way_to_reach_the_person(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    response = await client.post(
        "/v1/leads", headers={**owner.headers, **_key("no-contact")}, json={"name": "No contact"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_lead"


async def test_an_agent_can_add_a_lead_and_the_same_phone_is_not_taken_twice(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    first = await client.post(
        "/v1/leads",
        headers={**agent, **_key("agent-1")},
        json={"name": "Meera", "phone": "9000000001"},
    )
    assert first.status_code == 201, first.text
    # The same phone triggers a duplicate warning when skipDuplicateCheck is not set.
    warned = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("owner-1")},
        json={"name": "Someone else", "phone": "9000000001"},
    )
    assert warned.status_code == 409, warned.text
    assert warned.json()["error"]["code"] == "duplicate_contact_leads"
    # With the flag, the same phone joins the existing contact as a new lead.
    second = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("owner-1b")},
        json={"name": "Someone else", "phone": "9000000001", "skipDuplicateCheck": True},
    )
    assert second.status_code == 201, second.text
    assert second.json()["customerId"] == first.json()["customerId"]


async def test_a_lead_on_a_converted_customers_phone_warns_before_renaming_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    first = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("customer-1")},
        json={"name": "Kavya Silks", "company": "Kavya Silks Pvt Ltd", "phone": "9000000701"},
    )
    assert first.status_code == 201, first.text
    converted = await client.post(
        f"/v1/leads/{first.json()['id']}/deal",
        headers=owner.headers,
        json={"name": "Saree order", "amount": "100000"},
    )
    assert converted.status_code == 200, converted.text
    body = {"name": "Rakesh Gupta", "phone": "9000000701"}
    warned = await client.post(
        "/v1/leads", headers={**owner.headers, **_key("customer-2")}, json=body
    )
    assert warned.status_code == 409, warned.text
    said = warned.json()["error"]["message"]
    assert "already a customer: Kavya Silks (Kavya Silks Pvt Ltd)" in said
    assert 'renames the customer from "Kavya Silks" to "Rakesh Gupta"' in said
    customer = f"/v1/contacts/{first.json()['customerId']}"
    assert (await client.get(customer, headers=owner.headers)).json()["name"] == "Kavya Silks"
    added = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("customer-3")},
        json={**body, "skipDuplicateCheck": True},
    )
    assert added.status_code == 201, added.text
    assert (await client.get(customer, headers=owner.headers)).json()["name"] == "Rakesh Gupta"


async def test_a_typed_lead_that_renames_the_customer_records_it_and_moves_the_company(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    first = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("rename-1")},
        json={"name": "Asha Kapoor", "company": "Kapoor Linen", "phone": "9000000011"},
    )
    assert first.status_code == 201, first.text
    second = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("rename-2")},
        json={
            "name": "Asha Verma",
            "company": "Verma Silks",
            "phone": "9000000011",
            "skipDuplicateCheck": True,
        },
    )
    assert second.status_code == 201, second.text
    events = (
        await client.get(f"/v1/leads/{second.json()['id']}/events", headers=owner.headers)
    ).json()
    captured = next(item for item in events if item["action"] == "lead.captured")
    assert captured["details"]["result"] == "merged"
    assert captured["details"]["from_name"] == "Asha Kapoor"
    assert captured["details"]["to_name"] == "Asha Verma"
    assert captured["details"]["from_company"] == "Kapoor Linen"
    assert captured["details"]["to_company"] == "Verma Silks"
    # The person now works at the company typed, so they move to that company's account.
    async with admin_engine.connect() as db:
        account = await db.scalar(
            text(
                "SELECT a.name FROM contacts c JOIN crm_accounts a ON a.id = c.account_id"
                " WHERE c.id = :id"
            ),
            {"id": int(second.json()["customerId"])},
        )
    assert account == "Verma Silks"


async def test_follow_up_counts_equal_what_their_filters_list(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    for index, days in enumerate((-2, 0, 1)):
        created = await client.post(
            "/v1/leads",
            headers={**owner.headers, **_key(f"due-{index}")},
            json={"name": f"Due {index}", "phone": f"900000002{index}"},
        )
        assert created.status_code == 201, created.text
        async with admin_engine.begin() as db:
            await db.execute(
                text(
                    "UPDATE leads SET next_follow_up_on = (now() AT TIME ZONE 'Asia/Kolkata')::date"
                    " + CAST(:days AS integer) WHERE id = :id"
                ),
                {"days": days, "id": int(created.json()["id"])},
            )
    summary = (await client.get("/v1/leads/summary", headers=owner.headers)).json()
    for follow_up, count in (
        ("overdue", summary["overdue"]),
        ("due", summary["overdue"] + summary["dueToday"]),
    ):
        listed = await client.get(f"/v1/leads?follow_up={follow_up}", headers=owner.headers)
        assert len(listed.json()) == count == int(listed.headers["X-Total-Count"])
    assert (summary["overdue"], summary["dueToday"]) == (1, 1)


async def test_the_sources_list_leaves_out_the_manual_entry_connection(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    body = {"name": "Asha Traders", "phone": "9876543210", "source": "manual"}
    created = await client.post(
        "/v1/leads", headers={**owner.headers, **_key("lead-src")}, json=body
    )
    assert created.status_code == 201, created.text

    listed = await client.get("/v1/sources", headers=owner.headers)
    assert listed.status_code == 200, listed.text
    assert listed.json() == []


async def test_a_lead_with_a_bad_mobile_number_says_what_to_enter(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    response = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("bad-phone")},
        json={"name": "Bad phone", "phone": "abc-not-a-phone"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_lead"
    assert "country code" in response.json()["error"]["message"]


async def test_a_contact_with_no_whatsapp_conversation_returns_null(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    created = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("no-conv")},
        json={"name": "No chat yet", "phone": "9876543210"},
    )
    assert created.status_code == 201, created.text
    contact = created.json()["customerId"]
    found = await client.get(f"/v1/whatsapp/contacts/{contact}/conversation", headers=owner.headers)
    assert found.status_code == 200 and found.json() is None


async def test_blank_optional_fields_from_the_form_are_treated_as_empty(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    # The Add lead form sends every field, with "" for the ones left empty.
    body = {
        "name": "Phone only",
        "phone": "9876500001",
        "email": "",
        "company": "",
        "requirement": "",
    }
    created = await client.post(
        "/v1/leads", headers={**owner.headers, **_key("blank-1")}, json=body
    )
    assert created.status_code == 201, created.text
    assert created.json()["email"] is None

    body = {"name": "Email only", "phone": "", "email": "only@example.com"}
    created = await client.post(
        "/v1/leads", headers={**owner.headers, **_key("blank-2")}, json=body
    )
    assert created.status_code == 201, created.text

    body = {"name": "Bad phone", "phone": "abc-not-a-phone", "email": ""}
    refused = await client.post(
        "/v1/leads", headers={**owner.headers, **_key("blank-3")}, json=body
    )
    assert refused.status_code == 422
    assert "country code" in refused.json()["error"]["message"]


async def test_the_journey_shows_the_lead_source_and_what_each_change_was(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    body = {
        "name": "Kavya Rao",
        "company": "Kavya Textiles",
        "phone": "9876500111",
        "email": "kavya@example.com",
        "requirement": "Cotton for 200 shirts",
        "source": "manual",
    }
    made = await client.post("/v1/leads", headers={**owner.headers, **_key("j-1")}, json=body)
    lead = made.json()
    fields = {key: body[key] for key in ("name", "company", "phone", "requirement")}
    url = f"/v1/leads/{lead['id']}"
    email = {**fields, "email": "kavya.rao@example.com"}
    assert (await client.patch(url, headers=owner.headers, json=email)).status_code == 200
    stage = {**email, "stage": "contacted"}
    assert (await client.patch(url, headers=owner.headers, json=stage)).status_code == 200

    journey = await client.get(f"/v1/contacts/{lead['customerId']}/journey", headers=owner.headers)
    lines = [(e["title"], e["detail"]) for e in journey.json() if e["action"].startswith("lead.")]
    assert lines == [
        ("Lead created", "Source: Manual"),
        ("Email changed", ""),
        ("Stage changed", "New → Contacted"),
    ]


async def test_each_reassignment_is_on_the_lead_and_the_journey_from_whom_to_whom(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    rep_id = next(m["user_id"] for m in members if m["email"] == "rep@example.com")
    leads = [
        (
            await client.post(
                "/v1/leads",
                headers={**owner.headers, **_key(f"assign-{n}")},
                json={"name": f"Buyer {n}", "phone": f"900000090{n}"},
            )
        ).json()
        for n in (1, 2)
    ]
    ids = [lead["id"] for lead in leads]
    path = "/v1/leads/assign"
    given = await client.post(path, headers=owner.headers, json={"leadIds": ids, "ownerId": rep_id})
    assert given.status_code == 200, given.text
    back = await client.post(
        "/v1/contacts/bulk-assign",
        headers=owner.headers,
        json={"contactIds": [leads[0]["customerId"]], "ownerId": None},
    )
    assert back.status_code == 200, back.text
    claimed = await client.post(f"/v1/leads/{ids[0]}/claim", headers=rep)
    assert claimed.status_code == 200, claimed.text

    events = (await client.get(f"/v1/leads/{ids[0]}/events", headers=owner.headers)).json()
    said = [e["summary"] for e in events if e["action"] == "lead.assigned"]
    assert said == [
        "Member took it from the unassigned leads",
        "Unassigned (was with Member)",
        "Reassigned from Owner to Member",
    ]
    other = (await client.get(f"/v1/leads/{ids[1]}/events", headers=owner.headers)).json()
    assert [e["summary"] for e in other if e["action"] == "lead.assigned"] == [
        "Reassigned from Owner to Member"
    ]
    journey = (
        await client.get(f"/v1/contacts/{leads[0]['customerId']}/journey", headers=owner.headers)
    ).json()
    assert "Reassigned from Owner to Member" in [e["detail"] for e in journey]


async def test_new_leads_nobody_called_show_in_the_team_and_counts_follow_the_filters(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    for n in range(3):
        made = await client.post(
            "/v1/leads",
            headers={**owner.headers, **_key(f"call-{n}")},
            json={"name": f"Lead {n}", "phone": f"987654322{n}"},
        )
        assert made.status_code == 201, made.text
    lead = made.json()

    # No activities at all, and still on the team list with the leads to call.
    team = (await client.get("/v1/activities/team", headers=owner.headers)).json()
    assert [(m["userId"], m["toContact"], m["open"]) for m in team] == [(str(owner.user_id), 3, 0)]

    # A call planned for later today is neither on time nor late yet.
    later = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
    planned = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "call",
            "subject": "Ring",
            "leadId": lead["id"],
            "dueAt": later,
            "contactId": lead["customerId"],
        },
    )
    assert planned.status_code == 201, planned.text
    reps = (await client.get("/v1/crm/analytics/reps", headers=owner.headers)).json()["rows"]
    mine = next(r for r in reps if r["ownerId"] == str(owner.user_id))
    assert (mine["tasksDue"], mine["onTime"], mine["onTimePct"]) == (0, 0, None)

    every = (await client.get("/v1/leads/summary", headers=owner.headers)).json()
    some = (await client.get("/v1/leads/summary?q=Lead%202", headers=owner.headers)).json()
    assert (every["total"], some["total"]) == (3, 1)


async def test_a_wrong_field_says_what_is_wrong(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    long = await client.post(
        "/v1/leads",
        headers={**owner.headers, **_key("long")},
        json={"name": "x" * 500, "phone": "9876543210"},
    )
    assert long.status_code == 422
    assert long.json()["error"]["message"].startswith("Name is too long (")
