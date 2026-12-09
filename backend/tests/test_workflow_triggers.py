from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.business.engine import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite
from tests.test_finance_funds import LINE, SMALL
from tests.test_finance_records import _invoice, _key
from tests.test_workflow_runner import _company, _messages, _post, _runs, worker
from tests.test_workflow_runner import _workflow as _published

assert worker  # The worker's restricted login, shared with the runner tests.


async def _workflow(*args: Any, **extra: Any) -> str:
    """A workflow saved as a draft: these tests publish or switch it on themselves."""
    return await _published(*args, publish=False, **extra)


async def test_a_captured_lead_and_an_opened_ticket_start_their_workflows(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner, space = await _company(client, mailbox)
    catalog = (await client.get("/v1/business/automation-catalog", headers=owner.headers)).json()
    assert {"manual", "lead_created", "ticket_created", "spend_requested"} <= {
        item["type"] for item in catalog["triggers"]
    }
    on_lead = await _workflow(
        client,
        owner,
        [_post("New lead: {{lead.name}} wants {{lead.requirement}}")],
        trigger={"type": "lead_created"},
        requiresApproval=False,
    )
    on_ticket = await _workflow(
        client,
        owner,
        [_post("Ticket {{ticket.number}} ({{ticket.priority}}): {{ticket.subject}}")],
        name="Ticket alert",
        trigger={"type": "ticket_created"},
        requiresApproval=True,
    )
    # A draft does not start on events; only switched-on workflows do.
    await _workflow(client, owner, [_post("Draft")], name="Draft", trigger={"type": "lead_created"})
    for workflow in (on_lead, on_ticket):
        published = await client.post(
            f"/v1/business/automations/{workflow}/publish", headers=owner.headers, json={}
        )
        assert published.status_code == 200, published.text

    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "lead-1"},
        json={"name": "Asha Traders", "phone": "9876543210", "requirement": "40 cartons"},
    )
    assert lead.status_code == 201, lead.text
    ticket = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={
            "external_key": "tck-1",
            "number": "#1042",
            "subject": "Invoice total is wrong",
            "priority": "high",
        },
    )
    assert ticket.status_code == 201, ticket.text

    [lead_run] = await _runs(client, owner, on_lead)
    assert lead_run["status"] == "queued"
    assert lead_run["recordRef"] == {"lead_id": int(lead.json()["id"])}
    [ticket_run] = await _runs(client, owner, on_ticket)
    assert ticket_run["status"] == "pending_approval"

    assert await run_once(worker) is True
    assert await run_once(worker) is False
    assert await _messages(client, owner, space) == ["New lead: Asha Traders wants 40 cartons"]

    approve = f"/v1/business/automations/executions/{ticket_run['id']}/approve"
    assert (await client.post(approve, headers=owner.headers)).status_code == 200
    assert await run_once(worker) is True
    assert (await _runs(client, owner, on_ticket))[0]["status"] == "completed"
    assert set(await _messages(client, owner, space)) == {
        "New lead: Asha Traders wants 40 cartons",
        "Ticket #1001 (high): Invoice total is wrong",
    }


async def test_an_event_workflow_with_unsupported_steps_cannot_be_switched_on(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _ = await _company(client, mailbox)
    workflow = await _workflow(
        client,
        owner,
        [{"id": "crm", "module": "crm_sales", "action": "create_task"}],
        trigger={"type": "lead_created"},
    )
    published = await client.post(
        f"/v1/business/automations/{workflow}/publish", headers=owner.headers, json={}
    )
    assert published.status_code == 422
    assert "Add a follow-up" in published.json()["error"]["message"]


async def test_a_workflow_that_starts_on_its_own_is_switched_on_only_when_ready(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _ = await _company(client, mailbox)
    template = next(
        item
        for item in (
            await client.get("/v1/business/automation-templates", headers=owner.headers)
        ).json()
        if item["id"] == "new-lead-alert"
    )
    workflow = await _workflow(
        client, owner, template["steps"], trigger=template["trigger"], requiresApproval=False
    )
    listed = next(
        item
        for item in (await client.get("/v1/business/automations", headers=owner.headers)).json()
        if item["id"] == workflow
    )
    assert listed["problems"] == ["Step 1: choose the Team Chat channel to post in."]
    for path in ("on", "publish"):
        refused = await client.post(
            f"/v1/business/automations/{workflow}/{path}", headers=owner.headers, json={}
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["code"] == "not_ready"

    # A ticket's fields in a lead workflow are named, and so is a workflow with no steps.
    config = {"channel": "sales-floor", "message": "{{ticket.number}}"}
    step = {**template["steps"][0], "config": config}
    changed = await client.patch(
        f"/v1/business/automations/{workflow}", headers=owner.headers, json={"actions": [step]}
    )
    assert changed.json()["problems"] == [
        "Step 1 uses {{ticket.number}}, but this workflow does not start from a ticket."
    ]
    empty = await _workflow(client, owner, [], name="Empty")
    shown = (await client.get(f"/v1/business/automations/{empty}", headers=owner.headers)).json()
    assert shown["problems"] == ["Add a step: this workflow does nothing yet."]

    step["config"]["message"] = "New lead: {{lead.name}}"
    await client.patch(
        f"/v1/business/automations/{workflow}", headers=owner.headers, json={"actions": [step]}
    )
    switched = await client.post(f"/v1/business/automations/{workflow}/on", headers=owner.headers)
    assert switched.status_code == 200, switched.text
    assert switched.json()["status"] == "active" and switched.json()["problems"] == []


async def test_a_spend_request_and_a_credit_note_start_their_workflows(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner, space = await _company(client, mailbox)
    templates = {
        item["id"]: item
        for item in (
            await client.get("/v1/business/automation-templates", headers=owner.headers)
        ).json()
    }
    assert templates["spend-request-alert"]["trigger"] == {"type": "spend_requested"}
    spend_text = "{{spend.number}}: {{spend.amount}} for {{spend.purpose}}"
    note_text = "{{credit_note.kind}} {{credit_note.amount}}: {{credit_note.reason}}"
    for trigger, message in (("spend_requested", spend_text), ("credit_note_raised", note_text)):
        made = await _workflow(
            client,
            owner,
            [_post(message)],
            name=f"Alert on {trigger}",
            trigger={"type": trigger},
            requiresApproval=False,
        )
        on = await client.post(f"/v1/business/automations/{made}/on", headers=owner.headers)
        assert on.status_code == 200, on.text
    # A field the trigger does not give is named in words, not as a code.
    wrong = await _workflow(
        client,
        owner,
        [_post("{{spend.amount}}")],
        name="Wrong field",
        trigger={"type": "credit_note_raised"},
    )
    shown = (await client.get(f"/v1/business/automations/{wrong}", headers=owner.headers)).json()
    assert any("does not start from a spend request" in text for text in shown["problems"])

    line = await client.post("/v1/finance/budget-lines", headers=owner.headers, json=LINE)
    assert line.status_code == 201, line.text
    spend = await client.post(
        "/v1/finance/fund-requests", headers={**owner.headers, **_key("fr-wf")}, json=SMALL
    )
    assert spend.status_code == 201, spend.text
    invoice = await _invoice(client, owner)
    note = await client.post(
        f"/v1/finance/invoices/{invoice['id']}/credit-notes",
        headers={**owner.headers, **_key("cn-wf")},
        json={
            "amount_paise": 50000,
            "kind": "credit",
            "reason": "Late delivery",
            "noted_on": "2026-10-12",
        },
    )
    assert note.status_code == 201, note.text

    assert await run_once(worker) is True
    assert await run_once(worker) is True
    posted = await _messages(client, owner, space)
    assert any(text.endswith(": ₹3,000 for Packing tape restock") for text in posted), posted
    assert "Credit note ₹500: Late delivery" in posted


async def test_saving_a_draft_never_changes_or_switches_off_the_live_workflow(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner, space = await _company(client, mailbox)
    workflow = await _workflow(
        client,
        owner,
        [_post("New lead: {{lead.name}}")],
        trigger={"type": "lead_created"},
        requiresApproval=False,
    )
    on = await client.post(f"/v1/business/automations/{workflow}/on", headers=owner.headers)
    assert on.status_code == 200, on.text
    assert on.json()["liveVersion"] == 1 and on.json()["draftChanged"] is False

    # A half-set-up step in the draft: the workflow stays on, and the live version keeps running.
    broken = _post("No channel")
    broken["config"]["channel"] = ""
    saved = await client.patch(
        f"/v1/business/automations/{workflow}/draft",
        headers=owner.headers,
        json={"actions": [broken]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "active" and saved.json()["draftChanged"] is True
    assert any("Team Chat channel" in text for text in saved.json()["problems"])
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "lead-live"},
        json={"name": "Asha Traders", "phone": "9876543211"},
    )
    assert lead.status_code == 201, lead.text
    assert await run_once(worker) is True
    [first] = await _runs(client, owner, workflow)
    assert first["status"] == "completed" and first["version"] == 1
    assert await _messages(client, owner, space) == ["New lead: Asha Traders"]
    # Publishing a draft that is not ready is refused, and v1 stays live.
    refused = await client.post(
        f"/v1/business/automations/{workflow}/publish", headers=owner.headers, json={}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "not_ready"

    fixed = _post("Fresh lead: {{lead.name}} from {{lead.source}}")
    await client.patch(
        f"/v1/business/automations/{workflow}/draft",
        headers=owner.headers,
        json={"actions": [fixed]},
    )
    published = await client.post(
        f"/v1/business/automations/{workflow}/publish",
        headers=owner.headers,
        json={"changeNote": "Say where it came from"},
    )
    assert published.status_code == 200, published.text
    assert published.json()["liveVersion"] == 2 and published.json()["draftChanged"] is False
    second = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "lead-live-2"},
        json={"name": "Ravi Steel", "phone": "9876543212", "source": "manual"},
    )
    assert second.status_code == 201, second.text
    assert await run_once(worker) is True
    newest = (await _runs(client, owner, workflow))[0]
    assert newest["version"] == 2
    assert "Fresh lead: Ravi Steel from a team member" in await _messages(client, owner, space)

    versions = (
        await client.get(f"/v1/business/automations/{workflow}/versions", headers=owner.headers)
    ).json()
    assert [(v["version"], v["live"], v["changeNote"]) for v in versions] == [
        (2, True, "Say where it came from"),
        (1, False, "Switched on"),
    ]
    # Restoring v1 puts it in the draft; v2 stays live until the draft is published.
    restored = await client.post(
        f"/v1/business/automations/{workflow}/versions/1/restore", headers=owner.headers
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["actions"][0]["config"]["message"] == "New lead: {{lead.name}}"
    assert restored.json()["liveVersion"] == 2 and restored.json()["draftChanged"] is True


async def test_only_people_who_open_finance_build_workflows_on_its_records(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner, space = await _company(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "mgr@example.com", "manager")
    )
    as_manager = Account("mgr@example.com", manager["Authorization"][7:], "", 0, 0)
    catalog = (await client.get("/v1/business/automation-catalog", headers=manager)).json()
    offered = {item["type"] for item in catalog["triggers"]}
    assert "lead_created" in offered and "ticket_created" in offered
    assert not {"spend_requested", "credit_note_raised"} & offered
    templates = (await client.get("/v1/business/automation-templates", headers=manager)).json()
    assert "spend-request-alert" not in {item["id"] for item in templates}
    refused = await client.post(
        "/v1/business/automations",
        headers=manager,
        json={"name": "Spend", "trigger": {"type": "spend_requested"}, "actions": [_post("x")]},
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "trigger_closed"
    assert "Finance & Accounting" in refused.json()["error"]["message"]
    # A manager's own CRM workflow is unchanged.
    assert await _workflow(client, as_manager, [_post("Lead")], trigger={"type": "lead_created"})

    line = await client.post("/v1/finance/budget-lines", headers=owner.headers, json=LINE)
    assert line.status_code == 201, line.text
    spend = await client.post(
        "/v1/finance/fund-requests", headers={**owner.headers, **_key("fr-1")}, json=SMALL
    )
    assert spend.status_code == 201, spend.text
    # The Owner's spend workflow: the manager can't test, edit, publish or switch it on.
    theirs = await _workflow(
        client,
        owner,
        [_post("{{spend.number}} {{spend.purpose}}")],
        name="Spend alert",
        trigger={"type": "spend_requested"},
        requiresApproval=False,
    )
    base = f"/v1/business/automations/{theirs}"
    async with admin_engine.connect() as db:
        spend_id = await db.scalar(text("SELECT max(id) FROM finance_fund_requests"))
    tried = await client.post(
        f"{base}/test", headers=manager, json={"recordType": "spend", "recordId": spend_id}
    )
    assert tried.status_code == 404, tried.text
    for path, method, body in (
        ("/draft", "PATCH", {"name": "Spend alert 2"}),
        ("/publish", "POST", {}),
        ("/on", "POST", None),
    ):
        answer = await client.request(method, base + path, headers=manager, json=body)
        assert answer.status_code == 422, (path, answer.text)
        assert answer.json()["error"]["code"] == "trigger_closed"

    # Published by someone with Finance who then loses it: its runs skip the record.
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Finance builder", "permissions": ["automations:manage", "billing:manage"]},
    )
    assert role.status_code == 201, role.text
    builder = await accept_new(
        client, await invite(client, mailbox, owner, "fin@example.com", "Finance builder")
    )
    on = await client.post(f"{base}/on", headers=builder)
    assert on.status_code == 200, on.text
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    member_id = next(m["id"] for m in members if m["email"] == "fin@example.com")
    moved = await client.patch(
        f"/v1/members/{member_id}", headers=owner.headers, json={"role": "manager"}
    )
    assert moved.status_code == 200, moved.text
    later = await client.post(
        "/v1/finance/fund-requests",
        headers={**owner.headers, **_key("fr-2")},
        json={**SMALL, "key": "fund-2"},
    )
    assert later.status_code == 201, later.text
    assert await run_once(worker) is True
    [run] = [r for r in await _runs(client, owner, theirs) if r["status"] != "queued"]
    assert run["status"] == "skipped", run
    assert await _messages(client, owner, space) == []
