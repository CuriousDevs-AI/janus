"""Lists filter, sort, count and export on the server, within each person's reach."""

import csv
import io

import httpx
import pytest
from openpyxl import load_workbook  # type: ignore[import-untyped]
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], name: str, phone: str) -> dict:
    created = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": f"lead-{phone}"},
        json={"name": name, "phone": phone, "company": f"{name} Traders"},
    )
    assert created.status_code == 201, created.text
    return created.json()


def test_a_phone_is_found_as_people_type_it() -> None:
    from janus_api.core.phones import phone_like

    for typed in ("98765 41201", "+91 98765-41201", "098765 41201", "91 9876541201"):
        assert phone_like(typed) == "%9876541201%", typed
    assert phone_like("(98765) 412") == "%98765412%"
    assert phone_like("+44 20 7946 0958") == "%442079460958%"
    # Names and short text are matched as typed.
    assert phone_like("Meera") == "%Meera%" and phone_like("12") == "%12%"


def test_a_phone_is_shown_as_on_screen() -> None:
    from janus_api.core.phones import phone_shown

    assert phone_shown("+919876543823") == "+91 98765 43823"
    assert phone_shown("+91 98140 55501") == "+91 98140 55501"
    assert phone_shown("9876543823") == "+91 98765 43823"
    assert phone_shown("+14155550100") == "+1 41555 50100"
    assert phone_shown("1800-123") == "1800-123" and phone_shown(None) == ""


async def test_lead_list_counts_filters_and_sorts_on_the_server(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    names = ["Zoya", "Asha", "Meera", "Bala", "Kiran"]
    leads = [await _lead(client, owner.headers, n, f"98765432{i:02d}") for i, n in enumerate(names)]

    page = await client.get("/v1/leads?limit=2", headers=owner.headers)
    assert page.status_code == 200
    assert len(page.json()) == 2 and page.headers["X-Total-Count"] == "5"
    # Newest first, and the next page continues without repeats.
    assert page.json()[0]["id"] == leads[-1]["id"]
    last = page.json()[-1]["id"]
    nxt = await client.get(f"/v1/leads?limit=2&after_id={last}", headers=owner.headers)
    assert {r["id"] for r in nxt.json()}.isdisjoint({r["id"] for r in page.json()})

    by_name = (await client.get("/v1/leads?sort=name", headers=owner.headers)).json()
    assert [r["contactName"] for r in by_name] == sorted(names)
    two = (await client.get("/v1/leads?sort=name&limit=2", headers=owner.headers)).json()
    rest = (
        await client.get(f"/v1/leads?sort=name&after_id={two[-1]['id']}", headers=owner.headers)
    ).json()
    assert [r["contactName"] for r in two + rest] == sorted(names)

    # Owner: nobody's leads; the author owns every typed-in lead here.
    none = await client.get("/v1/leads?owner=none", headers=owner.headers)
    assert none.json() == [] and none.headers["X-Total-Count"] == "0"
    mine = await client.get("/v1/leads?owner=me", headers=owner.headers)
    assert mine.headers["X-Total-Count"] == "5"

    # Follow-up filters.
    lead = leads[0]
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE leads SET next_follow_up_on = '2020-01-01' WHERE id = :id"),
            {"id": int(lead["id"])},
        )
    overdue = await client.get("/v1/leads?follow_up=overdue", headers=owner.headers)
    assert [r["id"] for r in overdue.json()] == [lead["id"]]
    assert (await client.get("/v1/leads?follow_up=none", headers=owner.headers)).headers[
        "X-Total-Count"
    ] == "4"
    searched = await client.get("/v1/leads?q=meera", headers=owner.headers)
    assert searched.headers["X-Total-Count"] == "1"
    # A phone as Janus shows it or as people type it finds the lead; so does part of it.
    for typed, found in (
        ("98765 43202", "1"),
        ("+91 98765-43202", "1"),
        ("098765 43202", "1"),
        ("98765 432", "5"),
    ):
        by_phone = await client.get("/v1/leads", params={"q": typed}, headers=owner.headers)
        assert by_phone.headers["X-Total-Count"] == found, typed
    customers = await client.get(
        "/v1/customers", params={"q": "+91 98765 43202"}, headers=owner.headers
    )
    assert [c["name"] for c in customers.json()] == ["Meera"]
    assert (await client.get("/v1/leads?follow_up=bad", headers=owner.headers)).status_code == 422

    options = (await client.get("/v1/leads/filter-options", headers=owner.headers)).json()
    assert options["stageCounts"]["new"] == 5 and options["owners"][0]["count"] == 5


async def test_a_rep_counts_and_exports_only_their_own_leads(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    await _lead(client, owner.headers, "Owner Lead", "9811111111")
    await _lead(client, agent, "=Agent Lead", "9822222222")

    assert (await client.get("/v1/leads", headers=agent)).headers["X-Total-Count"] == "1"
    assert (await client.get("/v1/leads", headers=owner.headers)).headers["X-Total-Count"] == "2"
    options = (await client.get("/v1/leads/filter-options", headers=agent)).json()
    assert options["stageCounts"] == {"new": 1}

    exported = await client.get("/v1/crm/exports/leads?format=csv", headers=agent)
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert rows[0][0] == "Customer" and len(rows) == 2
    # A value that starts like a formula is kept as text.
    assert rows[1][0] == "'=Agent Lead"

    xlsx = await client.get("/v1/crm/exports/leads?format=xlsx", headers=owner.headers)
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    assert xlsx.headers["X-Export-Rows"] == "2"
    for kind in ("deals", "customers", "activities", "quotes"):
        response = await client.get(f"/v1/crm/exports/{kind}", headers=agent)
        assert response.status_code == 200, (kind, response.text)


async def test_an_export_warns_only_when_rows_were_left_out(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    from janus_api.crm import exports

    owner = await signup(client, mailbox)
    for i in range(3):
        await _lead(client, owner.headers, f"Lead {i}", f"98333333{i:02d}")

    # Exactly the limit: every row went out, so no warning.
    monkeypatch.setattr(exports, "MAX_ROWS", 3)
    exact = await client.get("/v1/crm/exports/leads?format=csv", headers=owner.headers)
    assert exact.status_code == 200, exact.text
    assert exact.headers["X-Export-Rows"] == "3"
    assert "X-Export-Truncated" not in exact.headers
    assert len(list(csv.reader(io.StringIO(exact.content.decode("utf-8-sig"))))) == 4

    # One more than the limit: the file stops at the limit and says so.
    monkeypatch.setattr(exports, "MAX_ROWS", 2)
    cut = await client.get("/v1/crm/exports/leads?format=csv", headers=owner.headers)
    assert cut.headers["X-Export-Rows"] == "2" and cut.headers["X-Export-Truncated"] == "2"
    assert len(list(csv.reader(io.StringIO(cut.content.decode("utf-8-sig"))))) == 3


async def test_deals_board_totals_paging_and_bulk_changes(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    deals = []
    for i, amount in enumerate(["1000.00", "2500.50", "400.00"]):
        lead = await _lead(client, owner.headers, f"Buyer {i}", f"98333333{i:02d}")
        made = await client.post(
            f"/v1/leads/{lead['id']}/deal",
            headers=owner.headers,
            json={"name": f"Order {i}", "amount": amount, "stage": "new"},
        )
        assert made.status_code == 200, made.text
        deals.append(made.json())

    # Money in the CSV exports is exact rupees and paise; the XLSX keeps it a number.
    exported = await client.get("/v1/crm/exports/deals?format=csv", headers=owner.headers)
    rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert sorted(row["Value (₹)"] for row in rows) == ["1000.00", "2500.50", "400.00"]
    customers = await client.get("/v1/crm/exports/customers?format=csv", headers=owner.headers)
    values = [
        r["Deal value (₹)"] for r in csv.DictReader(io.StringIO(customers.text.lstrip("\ufeff")))
    ]
    assert sorted(values) == ["1000.00", "2500.50", "400.00"]
    book = await client.get("/v1/crm/exports/deals?format=xlsx", headers=owner.headers)
    sheet = load_workbook(io.BytesIO(book.content)).active
    assert sorted(cell.value for cell in sheet["F"][1:]) == [400.0, 1000.0, 2500.5]

    listed = await client.get("/v1/deals?limit=2", headers=owner.headers)
    assert listed.headers["X-Total-Count"] == "3" and len(listed.json()) == 2
    # Recently changed first.
    assert listed.json()[0]["id"] == deals[-1]["id"]
    board = (await client.get("/v1/deals/board", headers=owner.headers)).json()
    assert board == [
        {
            "stage": "new",
            "count": 3,
            "amount": "3900.50",
            "unassignedCount": 0,
            "unassignedAmount": "0.00",
        }
    ]
    # A deal nobody owns is in the board's totals and said apart, as a rep's own pipeline omits it.
    pooled = await client.post(
        "/v1/leads/assign",
        headers=owner.headers,
        json={"leadIds": [deals[1]["leadId"]], "ownerId": None},
    )
    assert pooled.status_code == 200, pooled.text
    board = (await client.get("/v1/deals/board", headers=owner.headers)).json()
    assert (board[0]["count"], board[0]["unassignedCount"], board[0]["unassignedAmount"]) == (
        3,
        1,
        "2500.50",
    )
    assert (await client.get("/v1/deals?q=order 1", headers=owner.headers)).headers[
        "X-Total-Count"
    ] == "1"
    by_amount = (await client.get("/v1/deals?sort=amount", headers=owner.headers)).json()
    assert [d["amount"] for d in by_amount] == ["2500.50", "1000.00", "400.00"]

    ids = [d["id"] for d in deals]
    moved = await client.post(
        "/v1/deals/bulk",
        headers=owner.headers,
        json={"ids": ids[:2], "action": "stage", "stage": "qualified"},
    )
    assert moved.status_code == 200 and moved.json() == {"changed": 2, "failed": []}
    totals = (await client.get("/v1/deals/board", headers=owner.headers)).json()
    board = {b["stage"]: b for b in totals}
    assert board["qualified"]["count"] == 2 and board["new"]["amount"] == "400.00"
    dated = await client.post(
        "/v1/deals/bulk",
        headers=owner.headers,
        json={"ids": ids, "action": "close_date", "expectedCloseAt": "2020-01-31"},
    )
    assert dated.json()["changed"] == 3
    overdue = await client.get("/v1/deals?closing=overdue", headers=owner.headers)
    assert overdue.headers["X-Total-Count"] == "3"
    assert (await client.get("/v1/deals?stale=1", headers=owner.headers)).headers[
        "X-Total-Count"
    ] == "3"
    lost = await client.post(
        "/v1/deals/bulk",
        headers=owner.headers,
        json={"ids": ids, "action": "stage", "stage": "lost"},
    )
    assert lost.status_code == 422
    # Someone else's deals are reported, not changed.
    other = await client.post(
        "/v1/deals/bulk", headers=agent, json={"ids": ids[:1], "action": "stage", "stage": "new"}
    )
    assert other.status_code == 200
    assert other.json()["changed"] == 0 and other.json()["failed"][0]["id"] == ids[0]
    handed = await client.post(
        "/v1/deals/bulk", headers=agent, json={"ids": ids[:1], "action": "owner", "ownerId": None}
    )
    assert handed.json()["changed"] == 0


async def test_customers_filter_by_tag_and_deals_with_a_true_total(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    first = await _lead(client, owner.headers, "Anand", "9844444401")
    await _lead(client, owner.headers, "Bhavna", "9844444402")
    tag = (await client.post("/v1/tags", headers=owner.headers, json={"name": "VIP"})).json()
    tagged = await client.post(
        f"/v1/contacts/{first['customerId']}/tags", headers=owner.headers, json={"tagId": tag["id"]}
    )
    assert tagged.status_code == 204, tagged.text
    everyone = await client.get("/v1/customers", headers=owner.headers)
    assert everyone.headers["X-Total-Count"] == "2"
    only = await client.get(f"/v1/customers?tag_id={tag['id']}", headers=owner.headers)
    assert [r["name"] for r in only.json()] == ["Anand"] and only.headers["X-Total-Count"] == "1"
    none = await client.get("/v1/customers?has_deals=true", headers=owner.headers)
    assert none.headers["X-Total-Count"] == "0"
    named = (await client.get("/v1/customers?sort=name&limit=1", headers=owner.headers)).json()
    rest = (
        await client.get(
            f"/v1/customers?sort=name&after_id={named[0]['contactId']}", headers=owner.headers
        )
    ).json()
    assert [r["name"] for r in named + rest] == ["Anand", "Bhavna"]


async def test_bulk_tag_and_owner_on_add_stay_within_reach(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    mine = await _lead(client, owner.headers, "Owner Customer", "9855555501")
    theirs = await _lead(client, agent, "Agent Customer", "9855555502")
    tag = (await client.post("/v1/tags", headers=owner.headers, json={"name": "Wholesale"})).json()
    ids = [mine["customerId"], theirs["customerId"]]
    # The rep tags only the customer they may see.
    done = await client.post(
        "/v1/contacts/bulk-tag", headers=agent, json={"contactIds": ids, "tagId": tag["id"]}
    )
    assert done.status_code == 200 and done.json() == {"affected": 1}
    tagged = await client.get(f"/v1/customers?tag_id={tag['id']}", headers=owner.headers)
    assert [r["name"] for r in tagged.json()] == ["Agent Customer"]

    # A manager adds a lead for someone in the team; a rep cannot add one for someone else.
    agent_id = (await client.get("/v1/me", headers=agent)).json()["user"]["id"]
    given = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "for-agent"},
        json={"name": "Given", "phone": "9855555503", "ownerId": agent_id},
    )
    assert given.status_code == 201, given.text
    assert given.json()["ownerId"] == agent_id
    owner_id = (await client.get("/v1/me", headers=owner.headers)).json()["user"]["id"]
    blocked = await client.post(
        "/v1/leads",
        headers={**agent, "Idempotency-Key": "for-owner"},
        json={"name": "Nope", "phone": "9855555504", "ownerId": owner_id},
    )
    assert blocked.status_code == 403
