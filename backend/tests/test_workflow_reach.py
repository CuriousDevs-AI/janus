"""Who a workflow run acts as, and what it may reach: a run keeps acting as its publisher after
an approval (and on retry), Assign the lead offers and accepts only people the publisher may give
leads to (or the CRM's round robin) and tells the new owner, a run outside the publisher's team
says why it did nothing, switching on someone else's workflow makes the switcher its runner,
approvers are told a run waits, and smaller defaults (approval off, same-day due time, 404)."""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_workflow_crm import _drain, _flow, _lead, _member, _runs, _sql, _step
from tests.test_workflow_runner import worker

assert worker  # The worker's restricted login, shared with the runner tests.
IST = ZoneInfo("Asia/Kolkata")


async def _notices(client: httpx.AsyncClient, headers: dict[str, str]) -> list[dict[str, Any]]:
    listed = await client.get("/v1/business/automation-notices", headers=headers)
    assert listed.status_code == 200, listed.text
    return list(listed.json())


async def _bell(client: httpx.AsyncClient, headers: dict[str, str]) -> list[dict[str, Any]]:
    page = await client.get("/v1/notifications", headers=headers)
    assert page.status_code == 200, page.text
    return list(page.json()["items"])


async def test_after_an_approval_the_run_still_acts_as_the_publisher(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    # A channel only the manager has joined: a step acting as the approver could not post.
    channel = await client.post("/v1/team/channels", headers=manager, json={"name": "sales-alerts"})
    assert channel.status_code == 201, channel.text
    workflow = await _flow(
        client,
        manager,
        "Discount approval",
        {"type": "manual"},
        [
            _step("ok", "approval", {}, module="business"),
            _step(
                "post",
                "send_notification",
                {"channel": "sales-alerts", "message": "Discount approved"},
                module="communication",
            ),
        ],
    )
    started = await client.post(f"/v1/business/automations/{workflow}/run", headers=manager)
    assert started.status_code == 202, started.text
    assert await _drain(worker) == 1
    [waiting] = await _runs(client, manager, workflow)
    assert waiting["status"] == "pending_approval"
    # Everyone who may approve is told it waits; the manager cannot approve, so is not.
    [asked] = await _notices(client, owner.headers)
    assert asked["kind"] == "approval" and "waiting for your approval" in asked["message"]
    assert [n for n in await _notices(client, manager) if n["kind"] == "approval"] == []

    approve = f"/v1/business/automations/executions/{started.json()['id']}/approve"
    assert (await client.post(approve, headers=manager)).status_code == 403
    approved = await client.post(approve, headers=owner.headers)
    assert approved.status_code == 200, approved.text
    me = await _member(client, owner, "owner@example.com")
    assert approved.json()["approvedBy"] == me["user_id"]
    assert await _drain(worker) == 1
    [done] = await _runs(client, manager, workflow)
    assert done["status"] == "completed", done
    assert done["actedAs"] == "Member"  # The manager who published, not the Owner.
    assert [(s["id"], s["status"]) for s in done["steps"]] == [("ok", "approved"), ("post", "done")]
    assert done["steps"][0]["detail"] == "Approved by Owner"


async def test_a_workflow_that_asks_for_approval_tells_approvers_when_it_starts(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Qualify with approval",
        {"type": "lead_created"},
        [_step("tag", "add_tag", {"tagName": "checked"})],
        requiresApproval=True,
    )
    await _lead(client, owner, "approve-1")
    [run] = await _runs(client, owner.headers, workflow)
    assert run["status"] == "pending_approval"
    # The owner made the lead and is the only approver: told on the Workflows page.
    [asked] = await _notices(client, owner.headers)
    assert asked["kind"] == "approval" and asked["executionId"] == run["id"]


async def test_assign_the_lead_offers_and_accepts_only_people_the_publisher_may_assign(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    await accept_new(client, await invite(client, mailbox, owner, "priya@example.com", "agent"))
    arjun = await _member(client, owner, "arjun@example.com")
    priya = await _member(client, owner, "priya@example.com")

    catalog = (await client.get("/v1/business/automation-catalog", headers=manager)).json()
    # No team yet: the manager may give leads only to himself.
    offered = [c["value"] for c in catalog["choices"]["assignableOwners"]]
    assert offered == [arjun["user_id"]]
    assert catalog["you"] == {"wholeCompany": False, "canApprove": False}
    assert catalog["approvers"] == ["Owner"]
    everyone = (await client.get("/v1/business/automation-catalog", headers=owner.headers)).json()
    assert {c["value"] for c in everyone["choices"]["assignableOwners"]} >= {
        arjun["user_id"],
        priya["user_id"],
    }
    assert everyone["you"]["wholeCompany"] is True

    workflow = await _flow(
        client,
        manager,
        "Route to Priya",
        {"type": "lead_created"},
        [_step("assign", "assign_owner", {"ownerId": priya["user_id"]})],
        publish=False,
    )
    refused = await client.post(
        f"/v1/business/automations/{workflow}/publish", headers=manager, json={}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "outside_team"
    assert "is not in your team" in refused.json()["error"]["message"]
    # Round robin is always offered: it is checked against the team on each run.
    fixed = await client.patch(
        f"/v1/business/automations/{workflow}/draft",
        headers=manager,
        json={"actions": [_step("assign", "assign_owner", {"ownerId": "round_robin"})]},
    )
    assert fixed.status_code == 200, fixed.text
    published = await client.post(
        f"/v1/business/automations/{workflow}/publish", headers=manager, json={}
    )
    assert published.status_code == 200, published.text


async def test_round_robin_assignment_uses_the_crm_rotation_and_tells_the_new_owner(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    priya_headers = await accept_new(
        client, await invite(client, mailbox, owner, "priya@example.com", "agent")
    )
    rohan_headers = await accept_new(
        client, await invite(client, mailbox, owner, "rohan@example.com", "agent")
    )
    priya = await _member(client, owner, "priya@example.com")
    rohan = await _member(client, owner, "rohan@example.com")
    workflow = await _flow(
        client,
        owner.headers,
        "Share new leads",
        {"type": "lead_created"},
        [_step("assign", "assign_owner", {"ownerId": "round_robin"})],
    )
    # Without the CRM's round robin on, the step says how to fix it.
    await _lead(client, owner, "rr-0")
    assert await _drain(worker) == 1
    [failed] = await _runs(client, owner.headers, workflow)
    assert failed["status"] == "failed" and "Round robin is not on" in failed["error"]

    # The leads come in first, so only the workflow (not the lead form) takes the turns.
    first = await _lead(client, owner, "rr-1")
    second = await _lead(client, owner, "rr-2")
    await _sql(
        admin_engine,
        "UPDATE crm_workspaces SET assignment_mode = 'round_robin', "
        "assignment_members = ARRAY[:a, :b]::bigint[], assignment_cursor = 1",
        a=int(priya["user_id"]),
        b=int(rohan["user_id"]),
    )
    assert await _drain(worker) == 2
    owners = await _sql(
        admin_engine,
        "SELECT id, owner_id FROM leads WHERE id IN (:a, :b) ORDER BY id",
        a=int(first["id"]),
        b=int(second["id"]),
    )
    assert [str(o) for _, o in owners] == [priya["user_id"], rohan["user_id"]]
    runs = [r for r in await _runs(client, owner.headers, workflow) if r["status"] == "completed"]
    assert sorted(r["steps"][0]["detail"] for r in runs) == [
        "Assigned to Member (round robin)",
        "Assigned to Member (round robin)",
    ]
    # Each new owner hears about it, as when a lead is given by hand.
    for headers, lead in ((priya_headers, first), (rohan_headers, second)):
        [told] = await _bell(client, headers)
        assert told["kind"] == "lead_assigned" and told["link"].startswith(f"/leads/{lead['id']}")
    titles = [(await _bell(client, h))[0]["title"] for h in (priya_headers, rohan_headers)]
    assert titles == [
        "Owner gave you a new lead: Buyer rr-1",
        "Owner gave you a new lead: Buyer rr-2",
    ]


async def test_a_fixed_assignment_tells_the_new_owner(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    priya_headers = await accept_new(
        client, await invite(client, mailbox, owner, "priya@example.com", "agent")
    )
    priya = await _member(client, owner, "priya@example.com")
    await _flow(
        client,
        owner.headers,
        "Overflow to Priya",
        {"type": "lead_created"},
        [_step("assign", "assign_owner", {"ownerId": priya["user_id"]})],
    )
    lead = await _lead(client, owner, "fixed-1")
    assert await _drain(worker) == 1
    [told] = await _bell(client, priya_headers)
    assert told["kind"] == "lead_assigned" and told["link"].startswith(f"/leads/{lead['id']}")


async def test_a_run_on_a_lead_outside_the_managers_team_says_why_and_tells_the_owner(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    workflow = await _flow(
        client,
        manager,
        "New website lead",
        {"type": "lead_created"},
        [_step("tag", "add_tag", {"tagName": "web"})],
    )
    await _lead(client, owner, "skip-1")  # The Owner's own lead: outside the manager's team.
    assert await _drain(worker) == 1
    [run] = await _runs(client, manager, workflow)
    assert run["status"] == "skipped"
    assert run["error"].startswith("Skipped: this lead belongs to Owner, who is outside the team")
    assert [(s["label"], s["status"]) for s in run["steps"]] == [("Record", "skipped")]
    [notice] = await _notices(client, manager)
    assert notice["kind"] == "skipped" and "did nothing" in notice["message"]
    # At most one notice an hour, however many runs are skipped.
    await _lead(client, owner, "skip-2")
    assert await _drain(worker) == 1
    assert len(await _notices(client, manager)) == 1


async def test_switching_on_someone_elses_workflow_makes_the_switcher_its_runner(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    priya_headers = await accept_new(
        client, await invite(client, mailbox, owner, "priya@example.com", "agent")
    )
    assert priya_headers
    priya = await _member(client, owner, "priya@example.com")
    tagging = await _flow(
        client,
        owner.headers,
        "Lead nurture",
        {"type": "lead_created"},
        [_step("tag", "add_tag", {"tagName": "nurture"})],
    )
    assert (await client.post(f"/v1/business/automations/{tagging}/off", headers=manager)).json()[
        "status"
    ] == "paused"
    on = await client.post(f"/v1/business/automations/{tagging}/on", headers=manager)
    assert on.status_code == 200, on.text
    # The same steps, a new version, and its runs act as the manager, with his reach.
    assert on.json()["status"] == "active" and on.json()["runAs"]["name"] == "Member"
    assert on.json()["liveVersion"] == 2
    versions = (
        await client.get(f"/v1/business/automations/{tagging}/versions", headers=manager)
    ).json()
    assert "Switched on by Member" in str(versions)

    # A step the manager could not publish keeps it off.
    routing = await _flow(
        client,
        owner.headers,
        "Route to Priya",
        {"type": "lead_created"},
        [_step("assign", "assign_owner", {"ownerId": priya["user_id"]})],
    )
    await client.post(f"/v1/business/automations/{routing}/off", headers=owner.headers)
    refused = await client.post(f"/v1/business/automations/{routing}/on", headers=manager)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "outside_team"
    shown = (await client.get(f"/v1/business/automations/{routing}", headers=owner.headers)).json()
    assert shown["status"] == "paused" and shown["runAs"]["name"] == "Owner"
    # Its own publisher switches it back on as before, with no new version.
    again = await client.post(f"/v1/business/automations/{routing}/on", headers=owner.headers)
    assert again.status_code == 200 and again.json()["liveVersion"] == 1


async def test_smaller_defaults_approval_off_same_day_due_time_and_missing_records(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/business/automations",
        headers=owner.headers,
        json={
            "name": "Call new leads",
            "trigger": {"type": "lead_created"},
            "actions": [
                _step(
                    "call",
                    "create_activity",
                    {"activityType": "call", "subject": "Call {{lead.name}}", "dueInDays": 0},
                )
            ],
        },
    )
    assert made.status_code == 201, made.text
    # Like the editor: it runs by itself unless it asks for approval.
    assert made.json()["requiresApproval"] is False
    workflow = made.json()["id"]
    missing = await client.post(
        f"/v1/business/automations/{workflow}/test",
        headers=owner.headers,
        json={"recordType": "lead", "recordId": 987654},
    )
    assert missing.status_code == 404, missing.text

    published = await client.post(
        f"/v1/business/automations/{workflow}/publish", headers=owner.headers, json={}
    )
    assert published.status_code == 200, published.text
    lead = await _lead(client, owner, "due-1")
    assert await _drain(worker) == 1
    [(due, created)] = await _sql(
        admin_engine,
        "SELECT due_at, created_at FROM crm_activities WHERE lead_id = :id",
        id=int(lead["id"]),
    )
    [(hours,)] = await _sql(admin_engine, "SELECT business_hours FROM tenants")
    # "The same day" is the end of the company's working day (India time), never "now".
    local: datetime = due.astimezone(IST)
    assert local.strftime("%H:%M") == str((hours or {}).get("end") or "18:30")
    assert due > created
