"""CRM workflows in the worker, under its restricted login: every CRM step, If/else branches, Wait
steps, deal and quote triggers with their records, lead trigger filters, test runs that keep
nothing, and runs people can act on (retry, cancel, reject), failure notices and auto-pause."""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.business import engine
from janus_api.business.engine import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_crm_deals_quotes import _deal, _items
from tests.test_workflow_runner import worker

assert worker  # The worker's restricted login, shared with the runner tests.
ALWAYS = {"windowStart": "00:00", "windowEnd": "23:59", "days": [0, 1, 2, 3, 4, 5, 6]}

# Steps with a worker-role test in this file; chat steps are in test_chat_automation.py.
TESTED_HERE = {
    "condition",
    "wait",
    "approval",
    "send_notification",
    "create_task",
    "update_lead_stage",
    "assign_owner",
    "create_activity",
    "add_tag",
    "create_deal",
    "enroll_in_sequence",
}


@pytest.fixture(autouse=True)
async def clear_tags(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """Lead tags are per company; the shared clean-up does not clear them, so this does."""
    yield
    async with admin_engine.begin() as conn:
        await conn.execute(text("TRUNCATE crm_tags CASCADE"))


def _step(step_id: str, action: str, config: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"id": step_id, "action": action, "config": config, **more}


async def _flow(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    name: str,
    trigger: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    publish: bool = True,
    **extra: Any,
) -> str:
    made = await client.post(
        "/v1/business/automations",
        headers=headers,
        json={
            "name": name,
            "trigger": trigger,
            "actions": actions,
            "requiresApproval": False,
            **extra,
        },
    )
    assert made.status_code == 201, made.text
    if publish:
        published = await client.post(
            f"/v1/business/automations/{made.json()['id']}/publish", headers=headers, json={}
        )
        assert published.status_code == 200, published.text
    return str(made.json()["id"])


async def _lead(client: httpx.AsyncClient, owner: Account, key: str, **body: Any) -> dict[str, Any]:
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": key},
        json={"name": f"Buyer {key}", "phone": f"98{abs(hash(key)) % 10**8:08d}", **body},
    )
    assert made.status_code in (200, 201), made.text
    return dict(made.json())


async def _runs(
    client: httpx.AsyncClient, headers: dict[str, str], workflow: str, **query: str
) -> list[dict[str, Any]]:
    listed = await client.get(
        f"/v1/business/automations/{workflow}/runs", headers=headers, params=query
    )
    assert listed.status_code == 200, listed.text
    return list(listed.json())


async def _drain(worker: async_sessionmaker[AsyncSession]) -> int:
    ran = 0
    while await run_once(worker):
        ran += 1
    return ran


async def _member(client: httpx.AsyncClient, owner: Account, email: str) -> dict[str, Any]:
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    return dict(next(item for item in members if item["email"] == email))


async def _sql(admin_engine: AsyncEngine, statement: str, **values: Any) -> list[Any]:
    async with admin_engine.begin() as conn:
        result = await conn.execute(text(statement), values)
        return list(result.all()) if result.returns_rows else []


async def test_crm_steps_and_branches_run_in_the_worker_as_the_manager_who_published(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "priya@example.com", "manager")
    )
    priya = await _member(client, owner, "priya@example.com")
    walk_in = [
        {
            "field": "lead.source",
            "op": "eq",
            "value": "manual",
            "valueLabel": "Added by a team member",
        }
    ]
    workflow = await _flow(
        client,
        manager,
        "Walk-in leads",
        {"type": "lead_created"},
        [
            _step(
                "check",
                "condition",
                {"match": "all", "rules": walk_in},
                yes=[
                    _step("assign", "assign_owner", {"ownerId": priya["user_id"]}),
                    _step("stage", "update_lead_stage", {"stage": "contacted"}),
                    _step("tag", "add_tag", {"tagName": "Walk-in"}),
                    _step(
                        "call",
                        "create_activity",
                        {"activityType": "call", "subject": "Call {{lead.name}}", "dueInDays": 1},
                    ),
                    _step(
                        "deal",
                        "create_deal",
                        {"name": "{{lead.company}} racks", "amount": "250000"},
                    ),
                ],
                no=[_step("other", "add_tag", {"tagName": "Not walk-in"})],
            )
        ],
    )
    shown = (await client.get(f"/v1/business/automations/{workflow}", headers=manager)).json()
    assert shown["runAs"]["name"] == "Member" and shown["liveVersion"] == 1

    lead = await _lead(client, owner, "walk-1", company="Ramesh Traders")
    # In the pool (nobody's yet), so within the manager's reach: his runs act on his team's
    # records and the pool only.
    await _sql(admin_engine, "UPDATE leads SET owner_id = NULL WHERE id = :id", id=int(lead["id"]))
    assert await _drain(worker) == 1
    [run] = await _runs(client, manager, workflow)
    assert run["status"] == "completed", run
    assert run["actedAs"] == "Member" and run["subject"] == "Lead: Buyer walk-1"
    assert run["link"] == f"/leads/{lead['id']}"
    assert [(s["path"], s["status"]) for s in run["steps"]] == [
        ("0", "done"),
        ("0.yes.0", "done"),
        ("0.yes.1", "done"),
        ("0.yes.2", "done"),
        ("0.yes.3", "done"),
        ("0.yes.4", "done"),
    ]
    assert run["steps"][0]["branch"] == "yes" and run["steps"][0]["detail"].startswith("Yes: ")
    assert run["steps"][2]["detail"] == "Moved the lead from New to Contacted"

    [(owner_id, stage)] = await _sql(
        admin_engine, "SELECT owner_id, stage FROM leads WHERE id = :id", id=int(lead["id"])
    )
    assert (str(owner_id), stage) == (priya["user_id"], "converted")
    [(name, amount, deal_owner, forecast, deal_stage)] = await _sql(
        admin_engine,
        "SELECT name, amount, owner_id, forecast_category, stage FROM deals WHERE lead_id = :id",
        id=int(lead["id"]),
    )
    assert (name, amount, str(deal_owner), forecast, deal_stage) == (
        "Ramesh Traders racks",
        Decimal("250000.00"),
        priya["user_id"],
        "pipeline",
        "new",
    )
    tags = await _sql(
        admin_engine,
        "SELECT t.name FROM crm_tags t JOIN crm_lead_tags l ON l.tag_id = t.id "
        "WHERE l.lead_id = :id",
        id=int(lead["id"]),
    )
    assert [row[0] for row in tags] == ["Walk-in"]
    [(kind, subject, assigned)] = await _sql(
        admin_engine,
        "SELECT kind, subject, assigned_to FROM crm_activities WHERE lead_id = :id",
        id=int(lead["id"]),
    )
    assert (kind, subject, str(assigned)) == ("call", "Call Buyer walk-1", priya["user_id"])
    # The customer's journey credits the automation that scheduled the call, not the manager it
    # runs as, and says whose call it is.
    [(contact_id,)] = await _sql(
        admin_engine, "SELECT contact_id FROM leads WHERE id = :id", id=int(lead["id"])
    )
    journey = (await client.get(f"/v1/contacts/{contact_id}/journey", headers=owner.headers)).json()
    [made] = [event for event in journey if event["action"] == "activity.created"]
    assert (made["title"], made["userName"], made["userId"]) == (
        "Task scheduled by automation",
        "Walk-in leads",
        None,
    )
    assert made["detail"] == f"Call: Call Buyer walk-1 (for {priya['name']})"


async def test_a_lead_can_only_be_moved_to_real_lead_stages(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Bad stage",
        {"type": "lead_created"},
        [_step("s", "update_lead_stage", {"stage": "won"})],
        publish=False,
    )
    refused = await client.post(
        f"/v1/business/automations/{workflow}/publish", headers=owner.headers, json={}
    )
    assert (
        refused.status_code == 422
        and "New, Contacted, Qualified or Lost" in refused.json()["error"]["message"]
    )
    # A lead step on a workflow that starts by hand is caught before it is published.
    manual = await _flow(
        client,
        owner.headers,
        "By hand",
        {"type": "manual"},
        [_step("t", "add_tag", {"tagName": "x"})],
        publish=False,
    )
    problems = (
        await client.get(f"/v1/business/automations/{manual}", headers=owner.headers)
    ).json()["problems"]
    assert problems == [
        "Step 1 needs a workflow that starts from a lead (or from a deal, quote or chat that has "
        "one), and this one is run by hand."
    ]


async def test_a_wait_puts_the_run_to_sleep_and_it_carries_on_with_the_record_as_it_is_then(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Chase new leads",
        {"type": "lead_created"},
        [
            _step("wait", "wait", {"mode": "for", "amount": 2, "unit": "hours"}),
            _step(
                "still-new",
                "condition",
                {"rules": [{"field": "lead.stage", "op": "eq", "value": "new"}]},
                yes=[_step("chase", "add_tag", {"tagName": "Still new"})],
                no=[_step("moved", "add_tag", {"tagName": "Moved on"})],
            ),
        ],
    )
    lead = await _lead(client, owner, "wait-1")
    assert await run_once(worker) is True
    [waiting] = await _runs(client, owner.headers, workflow)
    assert waiting["status"] == "waiting" and waiting["wakeAt"] is not None
    assert waiting["steps"][-1]["detail"] == "Waiting for 2 hours"
    # Not due yet: the worker leaves it.
    assert await run_once(worker) is False

    moved = await client.patch(
        f"/v1/leads/{lead['id']}", headers=owner.headers, json={"stage": "qualified"}
    )
    assert moved.status_code == 200, moved.text
    await _sql(
        admin_engine,
        "UPDATE automation_executions SET wake_at = now() - interval '1 minute' WHERE id = :id",
        id=int(waiting["id"]),
    )
    assert await run_once(worker) is True
    [done] = await _runs(client, owner.headers, workflow)
    assert done["status"] == "completed"
    assert [(s["path"], s["status"]) for s in done["steps"]] == [
        ("0", "done"),
        ("1", "done"),
        ("1.no.0", "done"),
    ]
    assert done["steps"][0]["detail"] == "Waited, then carried on"
    assert done["steps"][1]["detail"].startswith("No: Lead stage is new (it is Qualified)")


async def test_a_task_step_reached_after_the_deal_is_decided_adds_no_task(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Call new leads later",
        {"type": "lead_created"},
        [
            _step("wait", "wait", {"mode": "for", "amount": 2, "unit": "hours"}),
            _step("call", "create_activity", {"activityType": "call", "subject": "Call them"}),
        ],
    )
    won = await _lead(client, owner, "decided-1")
    still_open = await _lead(client, owner, "decided-2")
    assert await _drain(worker) == 2
    # While the runs wait, one lead becomes a won deal and the other an open deal.
    deals = {}
    for lead, stage in ((won, "won"), (still_open, "new")):
        made = await client.post(
            f"/v1/leads/{lead['id']}/deal",
            headers=owner.headers,
            json={"name": f"Order {lead['id']}", "amount": "1000", "stage": stage},
        )
        assert made.status_code == 200, made.text
        deals[lead["id"]] = made.json()["id"]
    await _sql(
        admin_engine, "UPDATE automation_executions SET wake_at = now() - interval '1 minute'"
    )
    await _drain(worker)
    runs = {run["link"]: run for run in await _runs(client, owner.headers, workflow)}
    decided = runs[f"/leads/{won['id']}"]["steps"][-1]
    assert (decided["status"], decided["detail"]) == ("skipped", "Deal is won; no task added.")
    assert runs[f"/leads/{still_open['id']}"]["steps"][-1]["status"] == "done"
    tasks = await _sql(
        admin_engine,
        "SELECT lead_id, deal_id FROM crm_activities WHERE subject = 'Call them' AND kind = 'call'",
    )
    assert [(str(lead), str(deal)) for lead, deal in tasks] == [
        (still_open["id"], deals[still_open["id"]])
    ]


async def test_a_task_step_written_with_the_owner_keeps_a_copy_without_them(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    await _flow(
        client,
        owner.headers,
        "Call new leads",
        {"type": "lead_created"},
        [
            _step(
                "named",
                "create_activity",
                {"activityType": "call", "subject": "Call {{lead.name}} for {{lead.owner}}"},
            ),
            _step(
                "plain",
                "create_activity",
                {"activityType": "task", "subject": "Send {{lead.name}} the list"},
            ),
        ],
    )
    lead = await _lead(client, owner, "owner-copy-1")
    assert await _drain(worker) == 1
    rows = await _sql(
        admin_engine,
        "SELECT kind, subject, owner_hidden_text FROM crm_activities WHERE lead_id = :id"
        " AND source = 'automation' ORDER BY id",
        id=int(lead["id"]),
    )
    [(_, subject, copy), plain] = rows
    assert subject.startswith("Call Buyer owner-copy-1 for ") and "(owner hidden)" not in subject
    # Someone with Owner hidden reads the step's text with {{lead.owner}} hidden; a text that
    # does not name the owner has no copy (SQL NULL).
    assert copy == {"subject": "Call Buyer owner-copy-1 for (owner hidden)"}
    assert plain == ("task", "Send Buyer owner-copy-1 the list", None)


async def test_deal_triggers_give_the_deal_and_its_lead(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    channel = await client.post("/v1/team/channels", headers=owner.headers, json={"name": "wins"})
    assert channel.status_code == 201, channel.text
    workflow = await _flow(
        client,
        owner.headers,
        "Celebrate wins",
        {"type": "deal_won"},
        [
            _step(
                "post",
                "send_notification",
                {
                    "channel": "wins",
                    "message": "Won {{deal.name}} for {{deal.amount}} by {{deal.owner}} "
                    "({{lead.name}})",
                },
            )
        ],
    )
    deal_id = await _deal(client, owner, "won-1")
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    won = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={"name": deal["name"], "amount": "250000", "stage": "won", "version": deal["version"]},
    )
    assert won.status_code == 200, won.text
    assert await _drain(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["status"] == "completed", run
    assert run["subject"] == "Deal: Order won-1" and run["link"] == f"/deals/{deal_id}"
    posted = (
        await client.get(f"/v1/team/spaces/{channel.json()['id']}/messages", headers=owner.headers)
    ).json()
    assert [m["body"] for m in posted] == ["Won Order won-1 for ₹2,50,000 by Owner (Buyer won-1)"]


async def test_quote_triggers_give_the_quote_its_deal_and_its_lead(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    channel = await client.post("/v1/team/channels", headers=owner.headers, json={"name": "quotes"})
    assert channel.status_code == 201, channel.text
    workflow = await _flow(
        client,
        owner.headers,
        "Quote sent",
        {"type": "quote_sent"},
        [
            _step(
                "post",
                "send_notification",
                {
                    "channel": "quotes",
                    "message": "{{quote.number}} ({{quote.total}}, {{quote.status}}) for "
                    "{{deal.name}}, {{lead.name}}",
                },
            )
        ],
    )
    deal_id = await _deal(client, owner, "quote-1")
    await _items(client, owner.headers, deal_id)
    quote = await client.post(
        f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": False}
    )
    assert quote.status_code in (200, 201), quote.text
    sent = await client.patch(
        f"/v1/quotes/{quote.json()['id']}", headers=owner.headers, json={"status": "sent"}
    )
    assert sent.status_code == 200, sent.text
    # Sending the quote fires quote_sent from the Quotes module, in the same transaction.
    assert await _drain(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["status"] == "completed", run
    posted = (
        await client.get(f"/v1/team/spaces/{channel.json()['id']}/messages", headers=owner.headers)
    ).json()
    assert [m["body"] for m in posted] == [
        "QT/26-27/0001 (₹2,134.71, Sent) for Order quote-1, Buyer quote-1"
    ]


async def test_lead_triggers_filter_on_source_and_owner(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    tag = [_step("tag", "add_tag", {"tagName": "seen"})]
    manual = await _flow(
        client, owner.headers, "Typed in", {"type": "lead_created", "sources": ["manual"]}, tag
    )
    indiamart = await _flow(
        client, owner.headers, "IndiaMART", {"type": "lead_created", "sources": ["indiamart"]}, tag
    )
    unassigned = await _flow(
        client, owner.headers, "Nobody's", {"type": "lead_created", "owner": "unassigned"}, tag
    )
    await _lead(client, owner, "filter-1")
    assert await _drain(worker) == 1
    assert len(await _runs(client, owner.headers, manual)) == 1
    assert await _runs(client, owner.headers, indiamart) == []
    # A lead typed in is its creator's, so it is not unassigned.
    assert await _runs(client, owner.headers, unassigned) == []


async def test_a_test_run_uses_a_real_record_and_keeps_nothing(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await invite(client, mailbox, owner, "ravi@example.com", "agent")
    workflow = await _flow(
        client,
        owner.headers,
        "Qualify",
        {"type": "lead_created"},
        [
            _step("stage", "update_lead_stage", {"stage": "contacted"}),
            _step("wait", "wait", {"mode": "for", "amount": 1, "unit": "days"}),
            _step(
                "check",
                "condition",
                {"rules": [{"field": "lead.requirement", "op": "contains", "value": "racks"}]},
                yes=[_step("deal", "create_deal", {})],
                no=[],
            ),
        ],
        publish=False,
    )
    lead = await _lead(client, owner, "test-1", requirement="40 steel racks")
    no_record = await client.post(
        f"/v1/business/automations/{workflow}/test", headers=owner.headers, json={}
    )
    assert no_record.status_code == 422 and no_record.json()["error"]["code"] == "record_required"
    tested = await client.post(
        f"/v1/business/automations/{workflow}/test",
        headers=owner.headers,
        json={"recordType": "lead", "recordId": int(lead["id"])},
    )
    assert tested.status_code == 200, tested.text
    out = tested.json()
    assert out["status"] == "ok" and out["subject"] == "Lead: Buyer test-1"
    assert [(s["path"], s["status"]) for s in out["steps"]] == [
        ("0", "would_do"),
        ("1", "would_wait"),
        ("2", "would_do"),
        ("2.yes.0", "would_do"),
    ]
    assert out["steps"][0]["detail"] == "Would move the lead from New to Contacted"
    assert out["steps"][3]["detail"].startswith("Would create the deal “Buyer test-1”")
    # Nothing was kept: the lead is as it was, no deal, no run.
    [(stage,)] = await _sql(
        admin_engine, "SELECT stage FROM leads WHERE id = :id", id=int(lead["id"])
    )
    assert stage == "new"
    assert (
        await _sql(admin_engine, "SELECT id FROM deals WHERE lead_id = :id", id=int(lead["id"]))
        == []
    )
    assert await _runs(client, owner.headers, workflow) == []


async def test_a_failed_run_tells_its_owner_and_can_be_retried_once_fixed(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "priya@example.com", "manager")
    )
    priya = await _member(client, owner, "priya@example.com")
    me = await _member(client, owner, "owner@example.com")
    workflow = await _flow(
        client,
        manager,
        "Assign to owner",
        {"type": "lead_created"},
        [
            # To the manager himself: a manager's workflow assigns within his own reach.
            _step("assign", "assign_owner", {"ownerId": priya["user_id"]}),
            _step("tag", "add_tag", {"tagName": "routed"}),
        ],
        ownerId=int(me["user_id"]),
    )
    # The manager who published, whom runs act as, can no longer assign leads.
    demoted = await client.patch(
        f"/v1/members/{priya['id']}", headers=owner.headers, json={"role": "agent"}
    )
    assert demoted.status_code == 200, demoted.text
    lead = await _lead(client, owner, "fail-1")
    await _sql(admin_engine, "UPDATE leads SET owner_id = NULL WHERE id = :id", id=int(lead["id"]))
    assert await _drain(worker) == 1
    [failed] = await _runs(client, owner.headers, workflow)
    assert failed["status"] == "failed"
    assert failed["error"] == "Step 1 failed: The person this run acts for cannot assign leads."
    [notice] = (await client.get("/v1/business/automation-notices", headers=owner.headers)).json()
    assert notice["kind"] == "failed" and notice["workflowName"] == "Assign to owner"
    assert "cannot assign leads" in notice["message"]
    failures = await _runs(client, owner.headers, workflow, status="failed")
    assert [run["id"] for run in failures] == [failed["id"]]
    # The Advisor's incidents name the workflow, how many runs failed and why, from the server.
    advice = (await client.get("/v1/business/advisor", headers=owner.headers)).json()
    assert advice["failedRuns"] == [
        {
            "workflowId": workflow,
            "name": "Assign to owner",
            "count": 1,
            "reason": "Step 1 failed: The person this run acts for cannot assign leads.",
        }
    ]

    restored = await client.patch(
        f"/v1/members/{priya['id']}", headers=owner.headers, json={"role": "manager"}
    )
    assert restored.status_code == 200, restored.text
    retried = await client.post(
        f"/v1/business/automations/executions/{failed['id']}/retry", headers=owner.headers
    )
    assert retried.status_code == 200 and retried.json()["status"] == "queued"
    again = await client.post(
        f"/v1/business/automations/executions/{failed['id']}/retry", headers=owner.headers
    )
    assert again.status_code == 409
    assert await _drain(worker) == 1
    [done] = await _runs(client, owner.headers, workflow)
    assert done["status"] == "completed", done
    assert [s["status"] for s in done["steps"]] == ["retried", "done", "done"]
    shown = (await client.get(f"/v1/leads/{lead['id']}", headers=owner.headers)).json()
    assert shown["ownerId"] == priya["user_id"]
    read = await client.post("/v1/business/automation-notices/read", headers=owner.headers)
    assert read.status_code == 204
    assert (await client.get("/v1/business/automation-notices", headers=owner.headers)).json() == []


async def test_five_failed_runs_in_a_row_pause_the_workflow(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Broken tasks",
        {"type": "lead_created"},
        [
            _step(
                "task",
                "create_task",
                {"project": "prj-missing", "title": "Call {{lead.name}}"},
                module="projects_delivery",
            )
        ],
    )
    for index in range(5):
        await _lead(client, owner, f"pause-{index}")
    assert await _drain(worker) == 5
    shown = (await client.get(f"/v1/business/automations/{workflow}", headers=owner.headers)).json()
    assert shown["status"] == "paused" and shown["failureStreak"] == 5
    assert (
        shown["pausedReason"]
        == "Paused after 5 failed runs in a row: Step 1 failed: Project not found."
    )
    notices = (await client.get("/v1/business/automation-notices", headers=owner.headers)).json()
    # One failure notice an hour, and one when it paused.
    assert [n["kind"] for n in notices] == ["paused", "failed"]
    await _lead(client, owner, "pause-after")
    assert await _drain(worker) == 0
    [stats] = [
        s
        for s in (await client.get("/v1/business/automations/stats", headers=owner.headers)).json()
        if s["workflowId"] == workflow
    ]
    assert (stats["runs"], stats["failed"], stats["completed"], stats["waiting"]) == (5, 5, 0, 0)
    assert stats["lastError"] == "Step 1 failed: Project not found."
    # Switching it back on clears the count.
    on = await client.post(f"/v1/business/automations/{workflow}/on", headers=owner.headers)
    assert on.json()["status"] == "active" and on.json()["failureStreak"] == 0


async def test_waiting_runs_can_be_cancelled_and_approvals_rejected(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    sleepy = await _flow(
        client,
        owner.headers,
        "Later",
        {"type": "lead_created"},
        [
            _step("wait", "wait", {"mode": "for", "amount": 1, "unit": "days"}),
            _step("tag", "add_tag", {"tagName": "later"}),
        ],
    )
    await _lead(client, owner, "cancel-1")
    assert await run_once(worker) is True
    [waiting] = await _runs(client, owner.headers, sleepy, status="waiting")
    cancelled = await client.post(
        f"/v1/business/automations/executions/{waiting['id']}/cancel", headers=owner.headers
    )
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["steps"][-1]["status"] == "cancelled"
    await _sql(
        admin_engine,
        "UPDATE automation_executions SET wake_at = now() - interval '1 day' WHERE id = :id",
        id=int(waiting["id"]),
    )
    assert await run_once(worker) is False

    checked = await _flow(
        client,
        owner.headers,
        "Checked",
        {"type": "lead_created"},
        [_step("ok", "approval", {}), _step("tag", "add_tag", {"tagName": "approved"})],
    )
    await _lead(client, owner, "reject-1")
    assert await _drain(worker) == 2  # This one, and "Later" again, which goes back to sleep.
    [pending] = await _runs(client, owner.headers, checked)
    assert pending["status"] == "pending_approval"
    rejected = await client.post(
        f"/v1/business/automations/executions/{pending['id']}/reject",
        headers=owner.headers,
        json={"reason": "Not a real enquiry"},
    )
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert rejected.json()["error"] == "Turned down by Owner: Not a real enquiry"
    late = await client.post(
        f"/v1/business/automations/executions/{pending['id']}/approve", headers=owner.headers
    )
    assert late.status_code == 409


async def test_only_automation_managers_read_workflows_and_publishers_need_the_steps_permissions(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(
        client, await invite(client, mailbox, owner, "ravi@example.com", "agent")
    )
    for path in (
        "/v1/business/automations",
        "/v1/business/automations/executions",
        "/v1/business/automation-catalog",
        "/v1/business/automation-templates",
        "/v1/business/automations/stats",
    ):
        assert (await client.get(path, headers=agent)).status_code == 403, path
    crm = await _flow(
        client,
        owner.headers,
        "Leads",
        {"type": "lead_created"},
        [_step("t", "add_tag", {"tagName": "x"})],
    )
    support = await _flow(
        client,
        owner.headers,
        "Tickets",
        {"type": "ticket_created"},
        [
            _step(
                "p",
                "send_notification",
                {"channel": "x", "message": "{{ticket.number}}"},
                module="communication",
            )
        ],
        publish=False,
    )
    listed = (
        await client.get(
            "/v1/business/automations", headers=owner.headers, params={"module": "crm_sales"}
        )
    ).json()
    assert [item["id"] for item in listed] == [crm]
    everything = (await client.get("/v1/business/automations", headers=owner.headers)).json()
    assert {item["id"] for item in everything} == {crm, support}

    # Someone who builds workflows but cannot assign leads cannot publish one that does.
    ravi = await _member(client, owner, "ravi@example.com")
    [(tenant_id,)] = await _sql(
        admin_engine, "SELECT tenant_id FROM memberships WHERE id = :id", id=int(ravi["id"])
    )
    [(role_id,)] = await _sql(
        admin_engine,
        "INSERT INTO roles (tenant_id, name, permissions) VALUES (:t, 'builder', "
        "ARRAY['automations:manage', 'leads:read_own', 'leads:write']) RETURNING id",
        t=tenant_id,
    )
    await _sql(
        admin_engine,
        "UPDATE memberships SET role_id = :r WHERE id = :id",
        r=role_id,
        id=int(ravi["id"]),
    )
    workflow = await _flow(
        client,
        agent,
        "Route",
        {"type": "lead_created"},
        [_step("a", "assign_owner", {"ownerId": ravi["user_id"]})],
        publish=False,
    )
    refused = await client.post(
        f"/v1/business/automations/{workflow}/publish", headers=agent, json={}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "publisher_cannot"
    assert "assign leads" in refused.json()["error"]["message"]


async def test_a_workflow_adds_the_lead_to_a_sequence_once(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/sequences",
        headers=owner.headers,
        json={
            "name": "Welcome drip",
            "visibility": "company",
            "settings": {
                "windowStart": "00:00",
                "windowEnd": "23:59",
                "days": [0, 1, 2, 3, 4, 5, 6],
            },
        },
    )
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    call = {"kind": "call", "config": {"subject": "Call {{contact.first_name}}"}}
    put = await client.put(
        f"/v1/sequences/{sid}/steps", headers=owner.headers, json={"steps": [call]}
    )
    assert put.status_code == 200, put.text
    on = await client.post(f"/v1/sequences/{sid}/activate", headers=owner.headers)
    assert on.status_code == 200, on.text
    workflow = await _flow(
        client,
        owner.headers,
        "Welcome new leads",
        {"type": "lead_created"},
        [_step("seq", "enroll_in_sequence", {"sequenceId": sid})],
    )
    # A second workflow adding the same lead finds them already in: nobody is added twice.
    again = await _flow(
        client,
        owner.headers,
        "Also welcome them",
        {"type": "lead_created"},
        [_step("seq", "enroll_in_sequence", {"sequenceId": sid})],
    )
    lead = await _lead(client, owner, "seq-1")
    assert await _drain(worker) == 2
    details = []
    for flow in (workflow, again):
        [run] = await _runs(client, owner.headers, flow)
        assert run["status"] == "completed", run
        details.append(run["steps"][0]["detail"])
    assert sorted(details) == [
        "Added to the sequence “Welcome drip”",
        "Already in the sequence “Welcome drip”",
    ]
    people = (await client.get(f"/v1/sequences/{sid}/enrollments", headers=owner.headers)).json()[
        "items"
    ]
    assert [p["leadId"] for p in people] == [lead["id"]]
    # A test run tells the truth about a lead already in the sequence, and adds nobody.
    tested = await client.post(
        f"/v1/business/automations/{workflow}/test",
        headers=owner.headers,
        json={"recordType": "lead", "recordId": int(lead["id"])},
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["steps"][0]["detail"] == (
        "Would add nothing: the lead is already in the sequence “Welcome drip”"
    )
    people = (await client.get(f"/v1/sequences/{sid}/enrollments", headers=owner.headers)).json()[
        "items"
    ]
    assert len(people) == 1


def test_every_step_has_a_worker_test_and_the_helpers_say_things_plainly() -> None:
    from tests.test_workflow_ai import TESTED_AI
    from tests.test_workflow_reach_out import TESTED_THERE

    assert TESTED_HERE | TESTED_THERE | TESTED_AI | engine.CHAT_ACTIONS == set(engine.STEPS)
    assert engine.rupees(Decimal("250000")) == "₹2,50,000"
    assert engine.rupees(Decimal("1810.2")) == "₹1,810.20"
    assert engine.rupees(Decimal("12345678.05")) == "₹1,23,45,678.05"
    found = engine.Record(
        raw={"deal": {"expected_close": "2026-12-10", "amount": Decimal(500000)}},
        values={"deal": {"amount": "₹5,00,000"}},
    )
    start = datetime(2026, 11, 29, 6, 0, tzinfo=UTC)
    wake, words = engine.wake_time(
        {"mode": "until", "field": "deal.expected_close", "offsetDays": -3, "at": "10:00"},
        found,
        start,
    )
    assert (
        wake == datetime(2026, 12, 7, 4, 30, tzinfo=UTC) and words == "until 7 Dec 2026, 10:00 AM"
    )
    assert engine.wake_time({"mode": "for", "amount": 1, "unit": "days"}, found, start) == (
        start + timedelta(days=1),
        "for 1 day",
    )
    none, why = engine.wake_time({"mode": "until", "field": "quote.valid_until"}, found, start)
    assert none is None and why == "The quote has no valid until, so it carried on"
    big = {"match": "any", "rules": [{"field": "deal.amount", "op": "gte", "value": "500000"}]}
    assert engine.evaluate(big, found) == (True, "Yes: Deal amount is at least ₹5,00,000")
    small = {"rules": [{"field": "deal.amount", "op": "lt", "value": "100000"}]}
    assert engine.evaluate(small, found) == (
        False,
        "No: Deal amount is less than ₹1,00,000 (it is ₹5,00,000)",
    )
    # Waits that add up to more than 90 days are refused.
    long = [_step(str(i), "wait", {"mode": "for", "amount": 50, "unit": "days"}) for i in range(2)]
    assert "The waits add up to more than 90 days. Shorten them." in engine.problems(
        {"type": "manual"}, long
    )


async def test_a_lead_with_calls_tasks_and_a_sequence_can_be_deleted(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/sequences",
        headers=owner.headers,
        json={"name": "Welcome drip", "visibility": "company", "settings": ALWAYS},
    )
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    call = {"kind": "call", "config": {"subject": "Call {{contact.first_name}}"}}
    put = await client.put(
        f"/v1/sequences/{sid}/steps", headers=owner.headers, json={"steps": [call]}
    )
    assert put.status_code == 200, put.text
    assert (
        await client.post(f"/v1/sequences/{sid}/activate", headers=owner.headers)
    ).status_code == 200

    lead = await _lead(client, owner, "gone-1")
    lead_id, contact = int(lead["id"]), lead["customerId"]
    activity = {"leadId": lead["id"], "contactId": contact}
    done = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={"kind": "call", "subject": "First call", **activity},
    )
    assert done.status_code == 201, done.text
    completed = await client.post(
        f"/v1/activities/{done.json()['id']}/complete", headers=owner.headers, json={}
    )
    assert completed.status_code == 200, completed.text
    task = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={"kind": "task", "subject": "Send the price list", **activity},
    )
    assert task.status_code == 201, task.text
    enrolled = await client.post(
        f"/v1/sequences/{sid}/enrollments", headers=owner.headers, json={"leadIds": [lead["id"]]}
    )
    assert enrolled.status_code == 200, enrolled.text

    gone = await client.delete(f"/v1/leads/{lead_id}", headers=owner.headers)
    assert gone.status_code == 204, gone.text
    # The call already made stays on the customer's history; the open task is withdrawn; the
    # sequence enrolment went with the lead.
    rows = await _sql(
        admin_engine,
        "SELECT id, lead_id, contact_id, deleted_at IS NOT NULL FROM crm_activities"
        " WHERE id IN (:done, :task) ORDER BY id",
        done=int(done.json()["id"]),
        task=int(task.json()["id"]),
    )
    assert [tuple(r[1:]) for r in rows] == [(None, int(contact), False), (None, int(contact), True)]
    assert (
        await _sql(
            admin_engine, "SELECT id FROM crm_sequence_enrollments WHERE lead_id = :l", l=lead_id
        )
        == []
    )

    # A bulk delete removes what it can and keeps a lead with a deal.
    deal = await _deal(client, owner, "gone-deal")
    [(with_deal,)] = await _sql(
        admin_engine, "SELECT lead_id FROM deals WHERE id = :d", d=int(deal)
    )
    busy = await _lead(client, owner, "gone-2")
    await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={"kind": "task", "subject": "Follow up", "leadId": busy["id"]},
    )
    bulk = await client.post(
        "/v1/leads/bulk-delete",
        headers=owner.headers,
        json={"leadIds": [busy["id"], str(with_deal)]},
    )
    assert bulk.status_code == 200, bulk.text
    assert bulk.json()["affected"] == 1
    kept = await client.delete(f"/v1/leads/{with_deal}", headers=owner.headers)
    assert kept.status_code == 409 and kept.json()["error"]["code"] == "lead_has_deal"
    assert "mark the deal as lost" in kept.json()["error"]["message"]


async def test_a_deleted_lead_ends_its_runs_and_a_broken_run_never_holds_the_queue(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Chase new leads",
        {"type": "lead_created"},
        [
            _step("wait", "wait", {"mode": "for", "amount": 2, "unit": "hours"}),
            _step("chase", "add_tag", {"tagName": "Still new"}),
        ],
    )
    first = await _lead(client, owner, "runs-1")
    second = await _lead(client, owner, "runs-2")
    assert await _drain(worker) == 2
    runs = {r["recordRef"]["lead_id"]: r for r in await _runs(client, owner.headers, workflow)}
    assert {r["status"] for r in runs.values()} == {"waiting"}

    # Deleting a lead ends its waiting run, saying why.
    gone = await client.delete(f"/v1/leads/{first['id']}", headers=owner.headers)
    assert gone.status_code == 204, gone.text
    runs = {r["recordRef"]["lead_id"]: r for r in await _runs(client, owner.headers, workflow)}
    ended = runs[int(first["id"])]
    assert ended["status"] == "cancelled"
    assert ended["error"] == "The lead was deleted."
    assert ended["steps"][-1]["status"] == "cancelled"

    # A run that wakes to find its record gone (and was acted on before) fails cleanly.
    await _sql(
        admin_engine,
        "UPDATE automation_executions SET event = jsonb_set(event, '{lead_id}', '999999999'),"
        " wake_at = now() - interval '1 minute' WHERE id = :id",
        id=int(runs[int(second["id"])]["id"]),
    )
    assert await run_once(worker) is True
    [failed] = [r for r in await _runs(client, owner.headers, workflow) if r["status"] == "failed"]
    assert failed["error"] == "The lead this run is about no longer exists."

    # A run whose pass keeps breaking is failed after a few tries; the next run then goes.
    real = engine.carry_out

    async def breaks(db: AsyncSession, run: Any) -> None:
        if run.workflow_id == int(workflow_now) and run.event.get("lead_id") == int(third["id"]):
            raise RuntimeError("boom")
        await real(db, run)

    monkeypatch.setattr(engine, "carry_out", breaks)
    workflow_now = await _flow(
        client,
        owner.headers,
        "Tag at once",
        {"type": "lead_created"},
        [_step("tag", "add_tag", {"tagName": "Seen"})],
    )
    third = await _lead(client, owner, "runs-3")
    fourth = await _lead(client, owner, "runs-4")
    broke = 0
    for _ in range(10):
        try:
            if not await run_once(worker):
                break
        except RuntimeError:
            broke += 1
    assert broke == engine.MAX_BROKEN_TRIES
    after = {r["recordRef"]["lead_id"]: r for r in await _runs(client, owner.headers, workflow_now)}
    assert after[int(third["id"])]["status"] == "failed"
    assert "could not carry out this run" in after[int(third["id"])]["error"]
    assert after[int(fourth["id"])]["status"] == "completed"
    # The owner was told of the failed run once; the completed one after it cleared the count.
    notices = await _sql(
        admin_engine,
        "SELECT kind, execution_id FROM automation_notices WHERE workflow_id = :w",
        w=int(workflow_now),
    )
    assert [tuple(n) for n in notices] == [("failed", int(after[int(third["id"])]["id"]))]
    [(streak, status)] = await _sql(
        admin_engine,
        "SELECT failure_streak, status FROM automation_workflows WHERE id = :w",
        w=int(workflow_now),
    )
    assert (streak, status) == (0, "active")


async def test_runs_that_keep_breaking_pause_their_workflow_and_tell_the_owner(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Tag at once",
        {"type": "lead_created"},
        [_step("tag", "add_tag", {"tagName": "Seen"})],
    )

    async def breaks(db: AsyncSession, run: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(engine, "carry_out", breaks)
    for n in range(engine.PAUSE_AFTER):
        await _lead(client, owner, f"broken-{n}")
    broke = 0
    for _ in range(engine.PAUSE_AFTER * engine.MAX_BROKEN_TRIES + 1):
        try:
            if not await run_once(worker):
                break
        except RuntimeError:
            broke += 1
    assert broke == engine.PAUSE_AFTER * engine.MAX_BROKEN_TRIES
    [row] = await _sql(
        admin_engine,
        "SELECT status, failure_streak, paused_reason FROM automation_workflows WHERE id = :w",
        w=int(workflow),
    )
    assert row[:2] == ("paused", engine.PAUSE_AFTER)
    assert "could not carry out this run" in row[2]
    notices = await _sql(
        admin_engine,
        "SELECT kind FROM automation_notices WHERE workflow_id = :w ORDER BY id",
        w=int(workflow),
    )
    assert [n[0] for n in notices] == ["failed", "paused"]


async def test_a_broken_run_whose_failure_handling_breaks_too_still_ends_and_frees_the_queue(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Tag at once",
        {"type": "lead_created"},
        [_step("tag", "add_tag", {"tagName": "Seen"})],
    )

    async def after_breaks(db: AsyncSession, run: Any) -> list[tuple[int, dict[str, str]]]:
        await db.execute(
            text("UPDATE automation_workflows SET failure_streak = 99 WHERE id = :id"),
            {"id": run.workflow_id},
        )
        raise RuntimeError("after broke")

    monkeypatch.setattr(engine, "_after_run", after_breaks)
    await _lead(client, owner, "after-1")
    await _lead(client, owner, "after-2")
    broke = 0
    with caplog.at_level(logging.ERROR, logger="janus"):
        for _ in range(4 * engine.MAX_BROKEN_TRIES):
            try:
                if not await run_once(worker):
                    break
            except RuntimeError:
                broke += 1
    # Both runs end failed after their tries and nothing is left queued.
    assert broke == 2 * engine.MAX_BROKEN_TRIES
    runs = await _runs(client, owner.headers, workflow)
    assert sorted(r["status"] for r in runs) == ["failed", "failed"]
    assert all("could not carry out this run" in r["error"] for r in runs)
    # What the broken handling wrote was rolled back with its savepoint, and it was logged.
    [(streak,)] = await _sql(
        admin_engine,
        "SELECT failure_streak FROM automation_workflows WHERE id = :w",
        w=int(workflow),
    )
    assert streak == 0
    crashed = [r for r in caplog.records if "workflow_failure_handling_crashed" in r.getMessage()]
    assert len(crashed) == 2


async def test_ending_a_deleted_leads_runs_reads_only_the_open_runs(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Tag at once",
        {"type": "lead_created"},
        [_step("tag", "add_tag", {"tagName": "Seen"})],
    )
    async with admin_engine.connect() as conn:
        tx = await conn.begin()
        # Years of finished runs: ending a deleted lead's runs must not read them.
        tenant = await conn.scalar(
            text("SELECT tenant_id FROM automation_workflows WHERE id = :w"), {"w": int(workflow)}
        )
        await conn.execute(
            text(
                "INSERT INTO automation_executions (tenant_id, workflow_id, status, event)"
                " SELECT :t, :w, 'completed', jsonb_build_object('lead_id', g)"
                " FROM generate_series(1, 20000) g"
            ),
            {"t": tenant, "w": int(workflow)},
        )
        await conn.execute(text("ANALYZE automation_executions"))
        plan = "\n".join(
            row[0]
            for row in await conn.execute(
                text(
                    "EXPLAIN SELECT id FROM automation_executions WHERE tenant_id = :t"
                    " AND status IN ('queued', 'approved', 'waiting', 'pending_approval')"
                    " AND event->>'lead_id' IN ('7') FOR UPDATE SKIP LOCKED"
                ),
                {"t": tenant},
            )
        )
        assert "ix_automation_executions_open" in plan, plan
        await tx.rollback()


async def test_an_if_else_never_reads_a_field_hidden_from_the_person_it_runs_as(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.test_workflow_reach_out import _deal as _team_deal

    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    check = _step(
        "check",
        "condition",
        {"match": "all", "rules": [{"field": "deal.amount", "op": "gt", "value": "300000"}]},
        yes=[_step("big", "add_tag", {"tagName": "Big"})],
        no=[_step("small", "add_tag", {"tagName": "Small"})],
    )
    live = await _flow(client, manager, "Big deals", {"type": "deal_stage_changed"}, [check])
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "manager")
    hidden = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"amount": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text

    # Publishing a condition on a field the publisher can't see is refused, naming the field.
    draft = await _flow(
        client, manager, "Bigger deals", {"type": "deal_stage_changed"}, [check], publish=False
    )
    refused = await client.post(
        f"/v1/business/automations/{draft}/publish", headers=manager, json={}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "field_hidden"
    assert "Deal value" in refused.json()["error"]["message"]

    # A workflow already live fails its run, taking no branch.
    deal_id = await _team_deal(client, manager, "hidden-value")
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    moved = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={
            "name": deal["name"],
            "amount": "456789",
            "stage": "proposal",
            "version": deal["version"],
        },
    )
    assert moved.status_code == 200, moved.text
    await _drain(worker)
    [run] = await _runs(client, manager, live)
    assert run["status"] == "failed", run
    [step] = run["steps"]
    assert step["status"] == "failed" and "branch" not in step
    assert step["error"]["code"] == "field_hidden" and "Deal value" in step["error"]["message"]
    assert "4,56,789" not in str(run)


async def test_a_scheduled_run_keeps_summary_money_hidden_with_deal_value(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    from tests.test_workflow_reach_out import _deal as _team_deal

    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    made = await client.post("/v1/team/channels", headers=manager, json={"name": "mgr-notes"})
    assert made.status_code == 201, made.text
    deal_id = await _team_deal(client, manager, "summary-value")
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    valued = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={"name": deal["name"], "amount": "456789", "stage": "new", "version": deal["version"]},
    )
    assert valued.status_code == 200, valued.text

    daily = {"type": "schedule", "frequency": "daily", "at": "09:00"}

    def post(message: str) -> dict[str, Any]:
        return _step(
            "post",
            "send_notification",
            {"channel": "mgr-notes", "message": message},
            module="communication",
        )

    over = _step(
        "check",
        "condition",
        {"match": "all", "rules": [{"field": "summary.pipeline_value", "op": "gt", "value": "1"}]},
        yes=[post("over")],
        no=[post("not over")],
    )
    # Published while the manager could see deal values; the Owner hides them afterwards.
    live = await _flow(client, manager, "Over", daily, [over])
    figures = await _flow(client, manager, "Figures", daily, [post("{{summary.pipeline_value}}")])
    counts = await _flow(client, manager, "Counts", daily, [post("open {{summary.open_deals}}")])
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "manager")
    hidden = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"amount": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text

    draft = await _flow(client, manager, "Over again", daily, [over], publish=False)
    refused = await client.post(
        f"/v1/business/automations/{draft}/publish", headers=manager, json={}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "field_hidden"

    tried = await client.post(f"/v1/business/automations/{figures}/test", headers=manager, json={})
    assert tried.status_code == 200, tried.text
    assert tried.json()["steps"][0]["error"]["code"] == "field_hidden"
    assert "4,56,789" not in tried.text
    for workflow in (live, figures, counts):
        ran = await client.post(f"/v1/business/automations/{workflow}/run", headers=manager)
        assert ran.status_code == 202, ran.text
    await _drain(worker)
    for workflow in (live, figures):
        [run] = await _runs(client, manager, workflow)
        assert run["status"] == "failed", run
        assert run["steps"][0]["error"]["code"] == "field_hidden", run
        assert "4,56,789" not in str(run)
    [run] = await _runs(client, manager, counts)
    assert run["status"] == "completed", run
    messages = (
        await client.get(f"/v1/team/spaces/{made.json()['id']}/messages", headers=manager)
    ).json()
    assert [m["body"] for m in messages] == ["open 1"]


async def test_steps_save_the_records_own_text_and_send_out_only_what_the_runner_sees(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    """A task, deal or tag a workflow saves holds the lead's real text, and each reader sees it
    through their own field access; a project task (read without field access), a Team Chat post
    (text that leaves the record for people) and the run's own steps keep to what the person it
    runs as may see."""
    from tests.test_workflow_runner import PROJECT

    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    project = await client.post("/v1/project-records", headers=owner.headers, json=PROJECT)
    assert project.status_code == 201, project.text
    channel = await client.post("/v1/team/channels", headers=manager, json={"name": "mgr-notes"})
    assert channel.status_code == 201, channel.text
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "manager")
    hidden = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"phone": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text
    subject = "Call {{lead.name}} re {{lead.requirement}}"
    live = await _flow(
        client,
        manager,
        "New callers",
        {"type": "lead_created"},
        [
            _step("call", "create_activity", {"activityType": "task", "subject": subject}),
            _step("tag", "add_tag", {"tagName": "{{lead.company}}"}),
            _step(
                "plan",
                "create_task",
                {"project": "prj-200", "title": "Ring {{lead.name}}"},
                module="projects_delivery",
            ),
            _step(
                "post",
                "send_notification",
                {"channel": "mgr-notes", "message": "New: {{lead.name}}"},
                module="communication",
            ),
            _step("deal", "create_deal", {}),
        ],
    )
    phone = _step("phone", "create_activity", {"activityType": "task", "subject": "{{lead.phone}}"})
    dialler = await _flow(client, manager, "Dial", {"type": "lead_created"}, [phone])
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "caller-129"},
        json={
            "name": "Caller 98111 77723",
            "company": "Line 98111 77724",
            "phone": "+919811177723",
            "requirement": "call back on 98111 77723",
        },
    )
    assert made.status_code in (200, 201), made.text
    lead_id = int(made.json()["id"])
    await _sql(admin_engine, "UPDATE leads SET owner_id = NULL WHERE id = :id", id=lead_id)

    # A test run says what a real run does, in the words of the person it runs as.
    tried = await client.post(
        f"/v1/business/automations/{live}/test",
        headers=manager,
        json={"recordType": "lead", "recordId": str(lead_id)},
    )
    assert tried.status_code == 200, tried.text
    assert [s["detail"] for s in tried.json()["steps"]][-1] == (
        "Would create the deal “Caller (phone hidden)” at new, ₹0"
    )
    assert "98111" not in str(tried.json()["steps"])
    assert tried.json()["subject"] == "Lead: Caller (phone hidden)"
    # A test runs as the person testing: the Owner sees the record as it is.
    owners = await client.post(
        f"/v1/business/automations/{live}/test",
        headers=owner.headers,
        json={"recordType": "lead", "recordId": str(lead_id)},
    )
    assert owners.status_code == 200, owners.text
    assert owners.json()["subject"] == "Lead: Caller 98111 77723"
    await _drain(worker)

    [run] = await _runs(client, manager, live)
    assert run["status"] == "completed", run
    assert run["steps"][-1]["detail"] == "Created the deal “Caller (phone hidden)”"
    assert run["subject"] == "Lead: Caller (phone hidden)"
    assert "98111" not in str(run["steps"])
    # {{lead.phone}} stays refused for someone with Phone hidden.
    [refused] = await _runs(client, manager, dialler)
    assert refused["steps"][0]["error"]["code"] == "field_hidden", refused

    real_subject = "Call Caller 98111 77723 re call back on 98111 77723"
    saved = await _sql(
        admin_engine,
        "SELECT (SELECT subject FROM crm_activities WHERE lead_id = :id),"
        " (SELECT name FROM deals WHERE lead_id = :id),"
        " (SELECT name FROM crm_tags),"
        " (SELECT title FROM project_tasks WHERE external_key LIKE 'workflow-run-%')",
        id=lead_id,
    )
    assert tuple(saved[0]) == (
        real_subject,
        "Caller 98111 77723",
        "Line 98111 77724",
        "Ring Caller (phone hidden)",
    )
    messages = (
        await client.get(f"/v1/team/spaces/{channel.json()['id']}/messages", headers=manager)
    ).json()
    assert [m["body"] for m in messages] == ["New: Caller (phone hidden)"]

    deal_id = run["steps"][-1]["output"]["dealId"]
    for reader, name, task, tag in (
        (owner.headers, "Caller 98111 77723", real_subject, "Line 98111 77724"),
        (
            manager,
            "Caller (phone hidden)",
            "Call Caller (phone hidden) re call back on (phone hidden)",
            "Line (phone hidden)",
        ),
    ):
        deal = (await client.get(f"/v1/deals/{deal_id}", headers=reader)).json()
        assert deal["name"] == name, deal
        tasks = await client.get(
            "/v1/activities",
            headers=reader,
            # The run's own deal step withdrew its task (`lead_converted`).
            params={"scope": "all", "lead_id": lead_id, "bucket": "withdrawn"},
        )
        assert tasks.status_code == 200, tasks.text
        assert [t["subject"] for t in tasks.json()] == [task]
        tags = (await client.get(f"/v1/leads/{lead_id}/tags", headers=reader)).json()
        assert [t["name"] for t in tags] == [tag]
        everyone = (await client.get("/v1/tags", headers=reader)).json()
        assert [t["name"] for t in everyone] == [tag]
        planned = await client.get("/v1/project-records/prj-200/tasks", headers=reader)
        assert planned.status_code == 200, planned.text
        assert [t["title"] for t in planned.json()] == ["Ring Caller (phone hidden)"]
    # Tried again once the deal is there, the run names it as the person testing reads it.
    again = await client.post(
        f"/v1/business/automations/{live}/test",
        headers=manager,
        json={"recordType": "lead", "recordId": str(lead_id)},
    )
    assert again.status_code == 200, again.text
    assert again.json()["steps"][-1]["detail"] == (
        "The lead already has a deal: Caller (phone hidden)"
    )
    assert "98111" not in str(again.json()["steps"])

    # A deal step saves its next step and lost reason the same way.
    closer = await _flow(
        client,
        manager,
        "Close quiet callers",
        {"type": "deal_stage_changed", "stage": "proposal"},
        [
            _step("next", "update_deal", {"nextStep": "Call {{lead.name}}"}),
            _step(
                "lose",
                "update_deal",
                {
                    "stage": "lost",
                    "lostCategory": "no_budget",
                    "lostReason": "No answer on {{lead.requirement}}",
                },
            ),
        ],
    )
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    moved = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={"name": deal["name"], "amount": "0", "stage": "proposal", "version": deal["version"]},
    )
    assert moved.status_code == 200, moved.text
    await _drain(worker)
    [first] = await _runs(client, manager, closer)
    assert first["status"] == "completed", first
    assert first["steps"][0]["detail"] == "Changed the deal: next step “Call Caller (phone hidden)”"
    assert "98111" not in str(first["steps"])
    # Losing the deal clears its next step, so the step's own save is read from its audit row.
    kept = await _sql(
        admin_engine,
        "SELECT (SELECT details->>'next_step' FROM audit_log"
        "        WHERE action = 'deal.details_changed' ORDER BY id LIMIT 1),"
        " (SELECT lost_reason FROM deals WHERE id = :id)",
        id=deal_id,
    )
    assert tuple(kept[0]) == ("Call Caller 98111 77723", "No answer on call back on 98111 77723")
