import asyncio

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

PROJECT = {
    "external_key": "prj-300",
    "name": "Dock layout",
    "client": "Internal",
    "status": "active",
    "budget": "78000.00",
    "start_on": "2026-10-10",
    "end_on": "2026-11-20",
}


async def _setup(client: httpx.AsyncClient, mailbox: Mailbox):
    owner = await signup(client, mailbox)
    second = await accept_new(
        client, await invite(client, mailbox, owner, "second@example.com", role="owner")
    )
    await client.post("/v1/project-records", headers=owner.headers, json=PROJECT)
    owner_id = (await client.get("/v1/me", headers=owner.headers)).json()["user"]["id"]
    return owner, second, owner_id


async def test_hours_are_capped_at_twelve_a_day(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, owner_id = await _setup(client, mailbox)
    day = {"user_id": owner_id, "work_on": "2026-10-23", "hours": "8"}
    first = await client.post("/v1/project-records/prj-300/hours", headers=owner.headers, json=day)
    assert first.status_code == 201, first.text
    over = await client.post(
        "/v1/project-records/prj-300/hours", headers=owner.headers, json={**day, "hours": "5"}
    )
    assert over.status_code == 422
    assert over.json()["error"]["code"] == "day_over_12"
    other_day = await client.post(
        "/v1/project-records/prj-300/hours",
        headers=owner.headers,
        json={**day, "work_on": "2026-10-24", "hours": "5"},
    )
    assert other_day.status_code == 201


async def test_allocation_is_set_and_updated(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner, _, owner_id = await _setup(client, mailbox)
    set_once = await client.put(
        "/v1/project-records/prj-300/allocations",
        headers=owner.headers,
        json={"user_id": owner_id, "percent": 40},
    )
    assert set_once.status_code == 200 and set_once.json()["percent"] == 40
    updated = await client.put(
        "/v1/project-records/prj-300/allocations",
        headers=owner.headers,
        json={"user_id": owner_id, "percent": 60},
    )
    assert updated.json()["percent"] == 60


async def test_a_change_is_decided_by_someone_else_once(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, second, _ = await _setup(client, mailbox)
    requested = await client.post(
        "/v1/project-records/prj-300/changes",
        headers=owner.headers,
        json={"description": "Add a loading bay", "budget_change": "4000", "day_change": 2},
    )
    assert requested.status_code == 201, requested.text
    change_id = requested.json()["id"]
    assert requested.json()["status"] == "pending"
    asked_by = requested.json()["requested_by_name"]
    decided_by = (await client.get("/v1/me", headers=second)).json()["user"]["name"]
    assert asked_by and decided_by and asked_by != decided_by

    own = await client.post(
        f"/v1/project-records/prj-300/changes/{change_id}/decision",
        headers=owner.headers,
        json={"approve": True},
    )
    assert own.status_code == 403

    approved = await client.post(
        f"/v1/project-records/prj-300/changes/{change_id}/decision",
        headers=second,
        json={"approve": True},
    )
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    # Approving moves the project's plan, so the screens read it back from the server.
    [record] = (await client.get("/v1/project-records", headers=owner.headers)).json()
    assert (record["budget"], record["end_on"]) == ("82000.00", "2026-11-22")
    listed = (await client.get("/v1/project-records/changes", headers=owner.headers)).json()
    assert [
        (c["id"], c["project_key"], c["status"], c["requested_by_name"], c["decided_by_name"])
        for c in listed
    ] == [(change_id, "prj-300", "approved", asked_by, decided_by)]
    again = await client.post(
        f"/v1/project-records/prj-300/changes/{change_id}/decision",
        headers=second,
        json={"approve": False},
    )
    assert again.status_code == 409


async def test_a_change_cannot_end_a_project_before_it_starts(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, second, _ = await _setup(client, mailbox)
    url = "/v1/project-records/prj-300/changes"
    cut = {"description": "Cut it short", "budget_change": "-90000", "day_change": -60}
    requested = await client.post(url, headers=owner.headers, json=cut)
    refused = await client.post(
        f"{url}/{requested.json()['id']}/decision", headers=second, json={"approve": True}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "ends_before_start"
    smaller = await client.post(url, headers=owner.headers, json={**cut, "day_change": -5})
    approved = await client.post(
        f"{url}/{smaller.json()['id']}/decision", headers=second, json={"approve": True}
    )
    assert approved.status_code == 200
    [record] = (await client.get("/v1/project-records", headers=owner.headers)).json()
    # The budget does not go below nothing.
    assert (record["budget"], record["end_on"]) == ("0.00", "2026-11-15")
    pending = (await client.get("/v1/project-records/changes", headers=owner.headers)).json()
    assert [c["status"] for c in pending] == ["approved", "pending"]


async def test_effort_needs_project_rights_and_stays_in_the_company(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, owner_id = await _setup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    assert (
        await client.put(
            "/v1/project-records/prj-300/allocations",
            headers=agent,
            json={"user_id": owner_id, "percent": 10},
        )
    ).status_code == 403
    other = await signup(client, mailbox, "other@example.com")
    assert (
        await client.post(
            "/v1/project-records/prj-300/hours",
            headers=other.headers,
            json={"user_id": owner_id, "work_on": "2026-10-23", "hours": "2"},
        )
    ).status_code == 404


LINE = "/v1/finance/budget-lines"


async def _budgeted(client: httpx.AsyncClient, headers: dict[str, str], key: str | None) -> None:
    """A line with 10,000 and a project that drew its 1,000, as the Projects screen makes one.
    Without a `key` the draw is one from before draws were keyed on their project."""
    await client.post(
        LINE,
        headers=headers,
        json={
            "external_key": "line-ops",
            "name": "Operations",
            "owner_name": "Arjun Mehta",
            "allocated_paise": 1000000,
        },
    )
    await _draw(client, headers, key or "9f0c-old", 100000)
    created = await client.post(
        "/v1/project-records",
        headers=headers,
        json={**PROJECT, "external_key": "prj-7", "name": "Bay works", "budget": "1000.00"},
    )
    assert created.status_code == 201, created.text


async def _draw(client: httpx.AsyncClient, headers: dict[str, str], key: str, paise: int) -> None:
    drawn = await client.post(
        f"{LINE}/line-ops/draws",
        headers={**headers, "Idempotency-Key": key},
        json={"amount_paise": paise, "note": "Project: Bay works", "booked_on": "2026-10-10"},
    )
    assert drawn.status_code == 201, drawn.text


async def _drawn(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    [line] = (await client.get(LINE, headers=headers)).json()
    return int(line["drawn_paise"])


async def _change(
    client: httpx.AsyncClient, asker: dict[str, str], decider: dict[str, str], amount: str
) -> httpx.Response:
    url = "/v1/project-records/prj-7/changes"
    asked = await client.post(
        url,
        headers=asker,
        json={"description": "Wider bay", "budget_change": amount, "day_change": 0},
    )
    return await client.post(
        f"{url}/{asked.json()['id']}/decision", headers=decider, json={"approve": True}
    )


async def _close(client: httpx.AsyncClient, headers: dict[str, str], cost: str) -> httpx.Response:
    return await client.post(
        "/v1/project-records/prj-7/close", headers=headers, json={"cost": cost}
    )


@pytest.mark.parametrize("key", ["project:prj-7", None])
async def test_an_approved_change_moves_the_budget_line_and_closing_hands_back_what_is_left(
    client: httpx.AsyncClient, mailbox: Mailbox, key: str | None
) -> None:
    owner, second, _ = await _setup(client, mailbox)
    await _budgeted(client, owner.headers, key)

    raised = await _change(client, owner.headers, second, "5000")
    assert raised.json()["budget_move"]["amount_paise"] == 500000
    assert await _drawn(client, owner.headers) == 600000
    cut = await _change(client, owner.headers, second, "-600")
    assert cut.json()["budget_move"]["amount_paise"] == -60000
    assert await _drawn(client, owner.headers) == 540000
    # A cut past nothing hands back what the project held, not the size of the cut.
    await _change(client, owner.headers, second, "-9000")
    assert await _drawn(client, owner.headers) == 0
    await _change(client, owner.headers, second, "2000")
    assert await _drawn(client, owner.headers) == 200000

    # More than the line has left is refused, as a new project's budget is, and nothing moves.
    refused = await _change(client, owner.headers, second, "8000.01")
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "insufficient_budget"
    assert await _drawn(client, owner.headers) == 200000
    records = (await client.get("/v1/project-records", headers=owner.headers)).json()
    assert [r["budget"] for r in records if r["external_key"] == "prj-7"] == ["2000.00"]

    closed = await _close(client, owner.headers, "750.50")
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "done"
    assert closed.json()["budget_move"]["amount_paise"] == -124950
    assert await _drawn(client, owner.headers) == 75050
    assert (await _close(client, owner.headers, "0")).status_code == 409
    late = await _change(client, owner.headers, second, "100")
    assert late.status_code == 409 and late.json()["error"]["code"] == "closed"
    assert await _drawn(client, owner.headers) == 75050


@pytest.mark.parametrize("budget", [6000, 400])
async def test_a_budget_changed_before_changes_moved_money_releases_only_what_was_drawn(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine, budget: int
) -> None:
    owner, _, _ = await _setup(client, mailbox)
    await _budgeted(client, owner.headers, None)
    # Another project of the same name, and money of the line's own.
    await _draw(client, owner.headers, "project:prj-8", 300000)
    async with admin_engine.begin() as admin:
        await admin.execute(
            text("UPDATE projects SET budget = :b WHERE external_key = 'prj-7'"), {"b": budget}
        )
    closed = await _close(client, owner.headers, "100")
    assert closed.json()["budget_move"]["amount_paise"] == -90000
    assert await _drawn(client, owner.headers) == 310000


async def test_a_project_is_not_marked_done_without_handing_its_budget_back(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """A page open since before closing was done here releases by itself, then marks it done."""
    owner, _, _ = await _setup(client, mailbox)
    await _budgeted(client, owner.headers, None)
    released = await client.post(
        f"{LINE}/line-ops/releases",
        headers={**owner.headers, "Idempotency-Key": "4be1-old"},
        json={"amount_paise": 40000, "note": "Project: Bay works", "booked_on": "2026-10-10"},
    )
    assert released.status_code == 201, released.text
    done = await client.patch(
        "/v1/project-records/prj-7", headers=owner.headers, json={"status": "done"}
    )
    assert done.status_code == 409 and done.json()["error"]["code"] == "use_close"
    # Still open, so closing it hands back the rest, counting what that page released.
    closed = await _close(client, owner.headers, "100")
    assert closed.json()["budget_move"]["amount_paise"] == -50000
    assert await _drawn(client, owner.headers) == 10000


async def test_a_project_that_never_drew_changes_and_closes_without_moving_money(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, second, _ = await _setup(client, mailbox)
    await client.post(
        "/v1/project-records", headers=owner.headers, json={**PROJECT, "external_key": "prj-7"}
    )
    raised = await _change(client, owner.headers, second, "5000")
    assert raised.status_code == 200 and raised.json()["budget_move"] is None
    closed = await _close(client, owner.headers, "10")
    assert closed.status_code == 200 and closed.json()["budget_move"] is None


async def test_an_old_screens_change_reaches_the_server_once(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, second, _ = await _setup(client, mailbox)
    url = "/v1/project-records/prj-300/changes"
    old = {
        "description": "Add a loading bay",
        "budget_change": "10",
        "day_change": 0,
        "screen_id": "chg-1766",
    }
    sent = await asyncio.gather(
        *(client.post(url, headers=owner.headers, json=old) for _ in range(4))
    )
    assert sorted(r.status_code for r in sent) == [200, 200, 200, 201]
    [change_id] = {r.json()["id"] for r in sent}
    # Decided since, it is still the same change to a device that opens later.
    await client.post(f"{url}/{change_id}/decision", headers=second, json={"approve": False})
    late = await client.post(url, headers=owner.headers, json=old)
    assert (late.status_code, late.json()["id"], late.json()["status"]) == (
        200,
        change_id,
        "rejected",
    )
    # Asking for the same thing again on purpose is a new change, and so is another person's.
    fresh = {k: v for k, v in old.items() if k != "screen_id"}
    assert (await client.post(url, headers=owner.headers, json=fresh)).status_code == 201
    assert (await client.post(url, headers=second, json=old)).status_code == 201
    listed = (await client.get("/v1/project-records/changes", headers=owner.headers)).json()
    assert len(listed) == 3
