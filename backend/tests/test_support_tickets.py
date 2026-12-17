import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

TICKET = {
    "external_key": "tck-1",
    "number": "#1042",
    "subject": "Invoice total does not match the quote",
    "priority": "high",
}


async def _setup(client: httpx.AsyncClient, mailbox: Mailbox) -> Account:
    owner = await signup(client, mailbox)
    created = await client.post("/v1/support/tickets", headers=owner.headers, json=TICKET)
    assert created.status_code == 201, created.text
    return owner


async def test_ticket_is_booked_moved_assigned_and_resolved(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await _setup(client, mailbox)
    url = "/v1/support/tickets/tck-1"
    again = await client.post("/v1/support/tickets", headers=owner.headers, json=TICKET)
    # The server numbers tickets (the first is #1001); the number the screen sent is not kept.
    assert again.status_code == 200 and again.json()["number"] == "#1001"

    moved = await client.post(
        f"{url}/status", headers=owner.headers, json={"status": "in_progress"}
    )
    assert moved.status_code == 200 and moved.json()["status"] == "in_progress"

    assigned = await client.post(f"{url}/assign", headers=owner.headers, json={"assignee": "u-ana"})
    assert assigned.status_code == 200 and assigned.json()["assignee"] == "u-ana"

    resolved = await client.post(
        f"{url}/resolve", headers=owner.headers, json={"reason": "  Credit note issued  "}
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["resolution"] == "Credit note issued"

    twice = await client.post(f"{url}/resolve", headers=owner.headers, json={"reason": None})
    assert twice.status_code == 409 and twice.json()["error"]["code"] == "already_resolved"

    listed = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    assert [t["number"] for t in listed] == ["#1001"]
    assert listed[0]["status"] == "resolved" and listed[0]["assignee"] == "u-ana"

    async with admin_engine.connect() as admin:
        actions = (
            (
                await admin.execute(
                    text("SELECT action FROM audit_log WHERE action LIKE 'support.%' ORDER BY id")
                )
            )
            .scalars()
            .all()
        )
    assert actions == [
        "support.ticket_created",
        "support.ticket_status_changed",
        "support.ticket_assigned",
        "support.ticket_resolved",
    ]


async def test_agents_cannot_book_or_change_tickets(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await _setup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    assert (await client.get("/v1/support/tickets", headers=agent)).status_code == 403
    booked = await client.post(
        "/v1/support/tickets", headers=agent, json={**TICKET, "external_key": "tck-2"}
    )
    assert booked.status_code == 403
    changed = await client.post(
        "/v1/support/tickets/tck-1/status", headers=agent, json={"status": "closed"}
    )
    assert changed.status_code == 403


async def test_invalid_input_is_refused(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await _setup(client, mailbox)
    short = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={**TICKET, "external_key": "tck-3", "subject": "Hi"},
    )
    assert short.status_code == 422
    bad_priority = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={**TICKET, "external_key": "tck-4", "priority": "critical"},
    )
    assert bad_priority.status_code == 422
    # Resolving goes through its own step so the resolution text is always recorded.
    resolved_by_status = await client.post(
        "/v1/support/tickets/tck-1/status", headers=owner.headers, json={"status": "resolved"}
    )
    assert resolved_by_status.status_code == 422
    missing = await client.post(
        "/v1/support/tickets/tck-99/status", headers=owner.headers, json={"status": "closed"}
    )
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"

    listed = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    assert [t["status"] for t in listed] == ["open"]


async def test_another_company_cannot_see_or_change_the_ticket(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await _setup(client, mailbox)
    other = await signup(client, mailbox, "other@example.com")
    assert (await client.get("/v1/support/tickets", headers=other.headers)).json() == []
    moved = await client.post(
        "/v1/support/tickets/tck-1/status", headers=other.headers, json={"status": "closed"}
    )
    assert moved.status_code == 404
    listed = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    assert listed[0]["status"] == "open"


async def test_managers_work_tickets_in_their_support_workspace(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "lead@example.com", role="manager")
    )
    booked = await client.post(
        "/v1/support/tickets",
        headers=manager,
        json={**TICKET, "external_key": "tck-mgr"},
    )
    assert booked.status_code in (200, 201), booked.text
    listed = await client.get("/v1/support/tickets", headers=manager)
    assert listed.status_code == 200
    assert [item["external_key"] for item in listed.json()] == ["tck-mgr"]


async def test_description_is_persisted_and_returned(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    created = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={**TICKET, "description": "  50m of last lot had colour variation  "},
    )
    assert created.status_code == 201, created.text
    assert created.json()["description"] == "50m of last lot had colour variation"
    listed = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    assert listed[0]["description"] == "50m of last lot had colour variation"

    # Without a description, the field is null.
    no_desc = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={**TICKET, "external_key": "tck-no-desc"},
    )
    assert no_desc.status_code == 201
    assert no_desc.json()["description"] is None


async def test_list_tickets_is_paged(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    for i in range(5):
        created = await client.post(
            "/v1/support/tickets",
            headers=owner.headers,
            json={**TICKET, "external_key": f"tck-page-{i}", "number": f"#{i}"},
        )
        assert created.status_code == 201, created.text

    # Default limit returns all five (default 50, but only 5 exist).
    all_tickets = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    assert len(all_tickets) == 5

    # Explicit limit returns that many.
    page1 = (await client.get("/v1/support/tickets?limit=2", headers=owner.headers)).json()
    assert len(page1) == 2

    # Cursor-based pagination returns the next page.
    last_id = page1[-1]["id"]
    page2 = (
        await client.get(f"/v1/support/tickets?limit=2&after_id={last_id}", headers=owner.headers)
    ).json()
    assert len(page2) == 2
    assert page2[0]["id"] != page1[0]["id"]
    assert page2[0]["id"] != page1[1]["id"]


async def test_two_tickets_never_share_a_number(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await _setup(client, mailbox)
    # The screen once made numbers up from a hash, so two tickets could arrive with the same one.
    second = await client.post(
        "/v1/support/tickets", headers=owner.headers, json={**TICKET, "external_key": "tck-2"}
    )
    assert second.status_code == 201, second.text
    listed = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    assert [t["number"] for t in listed] == ["#1002", "#1001"]


async def test_the_list_is_searched_filtered_and_counted_on_the_server(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    opened = [
        ("t-1", "Invoice total does not match", "urgent", "Meera Shah"),
        ("t-2", "Delivery is late", "high", "Ravi Textiles"),
        ("t-3", "Password reset", "low", None),
        ("t-4", "Wrong GST on the bill", "medium", "Meera Shah"),
    ]
    for key, subject, priority, customer in opened:
        created = await client.post(
            "/v1/support/tickets",
            headers=owner.headers,
            json={
                "external_key": key,
                "subject": subject,
                "priority": priority,
                "customer": customer,
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["customer"] == customer
    await client.post(
        "/v1/support/tickets/t-2/status", headers=owner.headers, json={"status": "escalated"}
    )
    await client.post("/v1/support/tickets/t-1/resolve", headers=owner.headers, json={})

    async def keys(query: str) -> tuple[list[str], str]:
        listed = await client.get(f"/v1/support/tickets?{query}", headers=owner.headers)
        assert listed.status_code == 200, listed.text
        return [row["external_key"] for row in listed.json()], listed.headers["X-Total-Count"]

    # Newest first; the total counts every match, not the page.
    assert await keys("limit=2&after_id=0") == (["t-4", "t-3"], "4")
    # The customer's name, the issue and the number are searched, in any case.
    assert await keys("q=meera") == (["t-4", "t-1"], "2")
    assert await keys("q=late") == (["t-2"], "1")
    assert await keys("q=%231003") == (["t-3"], "1")
    assert await keys("status=escalated") == (["t-2"], "1")
    # Open urgent and high-priority tickets: the resolved urgent one is left out.
    assert await keys("urgent=true") == (["t-2"], "1")
    counts = await client.get("/v1/support/tickets/summary", headers=owner.headers)
    assert counts.json() == {"open": 2, "escalated": 1, "resolved": 1}


async def test_a_ticket_keeps_the_customer_it_was_opened_for(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    ids = {}
    for i, name in enumerate(("Meera Shah", "Ravi Twin", "Ravi Twin")):
        lead = await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": f"link-{i}"},
            json={"name": name, "phone": f"98000050{i:02d}", "skipDuplicateCheck": True},
        )
        assert lead.status_code == 201, lead.text
        ids.setdefault(name, []).append(lead.json()["customerId"])
    meera, twins = ids["Meera Shah"][0], ids["Ravi Twin"]

    async def opened(key: str, **extra: str) -> httpx.Response:
        return await client.post(
            "/v1/support/tickets",
            headers=owner.headers,
            json={"external_key": key, "subject": "Cannot log in", "priority": "low", **extra},
        )

    # Sent with the customer's id, or named exactly as one customer is, in any case.
    assert (await opened("l-1", contact_id=twins[1], customer="Ravi Twin")).json()[
        "contact_id"
    ] == twins[1]
    assert (await opened("l-2", customer=" meera SHAH ")).json()["contact_id"] == meera
    assert (await opened("l-3", customer="+919800005000")).json()["contact_id"] == meera
    # A name two customers share, or nobody has, links no one.
    assert (await opened("l-4", customer="Ravi Twin")).json()["contact_id"] is None
    assert (await opened("l-5", customer="Somebody Else")).json()["contact_id"] is None

    # Another company's customer can't be named by id.
    other = await signup(client, mailbox, "other@example.com")
    foreign = await client.post(
        "/v1/support/tickets",
        headers=other.headers,
        json={
            "external_key": "x-1",
            "subject": "Hello there",
            "priority": "low",
            "contact_id": meera,
            "customer": "Meera Shah",
        },
    )
    assert foreign.status_code == 422 and foreign.json()["error"]["code"] == "customer_not_found"
