"""Workflow steps that reach people and other apps, and change deals, in the worker under its
restricted login: Notify a person (bell, preferences), Send an email (customer through the
development backend with unsubscribe and consent, or a member), Call a webhook (signed, private
addresses refused, retried with backoff, the answer's HTTP code in the history), Update the deal
(through the deal service, owner within the team, a stage chain that stops), and approvers told
in the bell when a run waits."""

import hashlib
import hmac
import json
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.business import webhooks
from janus_api.crm.notifications import push_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_workflow_crm import _drain, _flow, _lead, _member, _runs, _sql, _step
from tests.test_workflow_runner import worker

assert worker  # The worker's restricted login, shared with the runner tests.

# Steps with a worker-role test in this file (test_workflow_crm checks every step has one).
TESTED_THERE = {"notify_person", "send_email", "call_webhook", "update_deal"}
PUBLIC = "93.184.216.34"


async def _bell(client: httpx.AsyncClient, headers: dict[str, str]) -> list[dict[str, Any]]:
    page = await client.get("/v1/notifications", headers=headers)
    assert page.status_code == 200, page.text
    return list(page.json()["items"])


async def _deal(client: httpx.AsyncClient, headers: dict[str, str], key: str, **values: Any) -> str:
    lead = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": key},
        json={"name": f"Buyer {key}", "phone": f"97{abs(hash(key)) % 10**8:08d}"},
    )
    assert lead.status_code in (200, 201), lead.text
    deal = await client.post(
        f"/v1/leads/{lead.json()['id']}/deal",
        headers=headers,
        json={"name": f"Order {key}", "amount": "100000", "stage": "new", **values},
    )
    assert deal.status_code == 200, deal.text
    return str(deal.json()["id"])


async def _move(
    client: httpx.AsyncClient, headers: dict[str, str], deal_id: str, stage: str
) -> None:
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=headers)).json()
    moved = await client.put(
        f"/v1/deals/{deal_id}",
        headers=headers,
        json={
            "name": deal["name"],
            "amount": deal["amount"],
            "stage": stage,
            "expectedCloseAt": deal.get("expectedCloseAt"),
            "version": deal["version"],
        },
    )
    assert moved.status_code == 200, moved.text


# --- Notify a person -----------------------------------------------------------------------------


async def test_notify_a_person_reaches_the_bell_and_follows_their_preferences(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    priya = await _member(client, owner, "priya@example.com")
    workflow = await _flow(
        client,
        owner.headers,
        "Tell the owner",
        {"type": "lead_created"},
        [
            _step(
                "tell",
                "notify_person",
                {"to": "owner", "title": "New lead: {{lead.name}}", "message": "Call today"},
                module="business",
            ),
            _step(
                "tell-priya",
                "notify_person",
                {"to": priya["user_id"], "title": "Heads up: {{lead.name}}"},
                module="business",
            ),
        ],
    )
    lead = await _lead(client, owner, "notify-1")
    assert await _drain(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["status"] == "completed", run
    assert run["steps"][0]["detail"] == "Told Owner: “New lead: Buyer notify-1”"
    assert run["steps"][1]["detail"] == "Told Member: “Heads up: Buyer notify-1”"
    [told] = [n for n in await _bell(client, owner.headers) if n["kind"] == "automation"]
    assert told["title"] == "New lead: Buyer notify-1" and told["body"] == "Call today"
    assert told["link"] == f"/leads/{lead['id']}?workspace=crm-sales"
    assert [n["title"] for n in await _bell(client, rep)] == ["Heads up: Buyer notify-1"]

    # The worker sends it to their browsers and email as their settings say: Priya asked for
    # email, and switched the bell off.
    prefs = (await client.get("/v1/notifications/preferences", headers=rep)).json()
    kinds = {item["kind"]: item for item in prefs["items"]}
    assert kinds["automation"]["inApp"] is True and kinds["automation"]["email"] is False
    assert kinds["workflow_approval"]["push"] is True
    saved = await client.put(
        "/v1/notifications/preferences",
        headers=rep,
        json={"items": [{"kind": "automation", "inApp": False, "push": False, "email": True}]},
    )
    assert saved.status_code == 200, saved.text
    assert await _bell(client, rep) == []
    sent_before = len(mailbox.messages)
    while await push_once(worker):
        pass
    assert [m[0] for m in mailbox.messages[sent_before:]] == ["priya@example.com"]
    # The company's defaults list the new kinds too.
    company = (await client.get("/v1/notifications/company-defaults", headers=owner.headers)).json()
    assert {"automation", "workflow_approval"} <= {item["kind"] for item in company["items"]}


async def test_notify_and_email_steps_need_a_record_owner_and_say_what_is_missing(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/business/automations",
        headers=owner.headers,
        json={
            "name": "By hand",
            "trigger": {"type": "manual"},
            "actions": [
                _step("a", "notify_person", {"to": "owner", "title": "Hi"}),
                _step("b", "send_email", {"to": "customer"}),
                _step("c", "update_deal", {}),
                _step("d", "call_webhook", {"url": "http://example.com/hook"}),
            ],
        },
    )
    assert made.status_code == 201, made.text
    problems = made.json()["problems"]
    assert any("no owner to tell" in p for p in problems), problems
    assert any("no customer to email" in p for p in problems), problems
    assert any("choose an email template, or write the subject" in p for p in problems)
    assert any("choose at least one thing to change on the deal" in p for p in problems)
    assert any("must start with https://" in p for p in problems), problems


# --- Send an email -------------------------------------------------------------------------------


async def test_send_an_email_to_the_customer_respects_consent_and_never_sends_for_real_here(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    template = await client.post(
        "/v1/templates",
        headers=owner.headers,
        json={
            "name": "Welcome",
            "channel": "email",
            "subject": "Thanks, {{lead.name}}",
            "bodyText": "Hello {{contact.first_name}}, "
            "we will call you about {{lead.requirement}}.",
        },
    )
    assert template.status_code == 201, template.text
    workflow = await _flow(
        client,
        owner.headers,
        "Welcome email",
        {"type": "lead_created"},
        [
            _step("mail", "send_email", {"to": "customer", "templateId": template.json()["id"]}),
            _step(
                "me",
                "send_email",
                {"to": "runner", "subject": "Emailed {{lead.name}}", "body": "Done."},
            ),
        ],
    )
    listed = (await client.get("/v1/business/automations", headers=owner.headers)).json()
    assert next(w for w in listed if w["id"] == workflow)["messagesCustomers"] is True
    before = len(mailbox.messages)
    await _lead(client, owner, "mail-1", email="asha@example.in", requirement="40 cartons")
    assert await _drain(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["status"] == "completed", run
    assert "not delivered" in run["steps"][0]["detail"]
    sent = mailbox.messages[before:]
    assert [(to, subject) for to, subject, _ in sent] == [
        ("asha@example.in", "Thanks, Buyer mail-1"),
        ("owner@example.com", "Emailed Buyer mail-1"),
    ]
    assert "Hello Buyer, we will call you about 40 cartons." in sent[0][2]
    assert "Unsubscribe:" in sent[0][2]
    assert "Sent by the workflow “Welcome email”" in sent[1][2]

    # Someone who asked not to be contacted is not emailed, and the run says so.
    lead = await _lead(client, owner, "mail-2", email="no@example.in")
    await _sql(
        admin_engine,
        "UPDATE contacts SET do_not_contact = true WHERE id = "
        "(SELECT contact_id FROM leads WHERE id = :id)",
        id=int(lead["id"]),
    )
    before = len(mailbox.messages)
    assert await _drain(worker) == 1
    latest = (await _runs(client, owner.headers, workflow))[0]
    assert latest["status"] == "completed"
    assert latest["steps"][0]["detail"] == "Not sent: the customer asked not to be contacted"
    assert [to for to, _, _ in mailbox.messages[before:]] == ["owner@example.com"]

    # A test run says what it would do and sends nothing.
    before = len(mailbox.messages)
    tested = await client.post(
        f"/v1/business/automations/{workflow}/test",
        headers=owner.headers,
        json={"recordType": "lead", "recordId": int(lead["id"])},
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["steps"][0]["detail"].startswith("Would not send: the customer asked")
    assert len(mailbox.messages) == before


# --- Call a webhook ------------------------------------------------------------------------------


async def test_call_a_webhook_signs_the_record_and_retries_a_busy_receiver(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []
    answers = [200, 503, 503, 503]

    def receive(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(answers.pop(0))

    async def lookup(host: str, port: int) -> list[str]:
        return {"hooks.example.com": [PUBLIC], "inside.example.com": ["10.0.0.7"]}[host]

    monkeypatch.setattr(webhooks, "TRANSPORT", httpx.MockTransport(receive))
    monkeypatch.setattr(webhooks, "RESOLVE", lookup)
    owner = await signup(client, mailbox)

    # Never to a private or local address, nor plain http.
    for url in ("https://127.0.0.1/hook", "https://localhost/hook", "http://hooks.example.com"):
        made = await client.post(
            "/v1/business/automations",
            headers=owner.headers,
            json={
                "name": f"Bad {url}",
                "trigger": {"type": "lead_created"},
                "actions": [_step("hook", "call_webhook", {"url": url})],
            },
        )
        published = await client.post(
            f"/v1/business/automations/{made.json()['id']}/publish",
            headers=owner.headers,
            json={},
        )
        assert published.status_code == 422, url

    workflow = await _flow(
        client,
        owner.headers,
        "Send to the ERP",
        {"type": "lead_created"},
        [_step("hook", "call_webhook", {"url": "https://hooks.example.com/janus?x=1"})],
    )
    lead = await _lead(client, owner, "hook-1")
    assert await _drain(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["status"] == "completed", run
    assert run["steps"][0]["detail"] == "Sent to hooks.example.com: HTTP 200"
    [request] = calls
    # Sent to the address that was checked, with the name kept for the host and TLS.
    assert request.url.host == PUBLIC and request.url.path == "/janus"
    assert request.headers["host"] == "hooks.example.com"
    body = json.loads(request.content)
    assert body["record"]["lead"]["name"] == "Buyer hook-1"
    assert body["workflow"] == {"id": workflow, "name": "Send to the ERP"}
    secret = (
        await client.get(
            f"/v1/business/automations/{workflow}/webhook-secret", headers=owner.headers
        )
    ).json()["secret"]
    signed = request.headers["x-janus-timestamp"].encode() + b"." + request.content
    expected = "sha256=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    assert request.headers["x-janus-signature"] == expected
    assert request.headers["x-janus-delivery"] == f"workflow-run-{run['id']}-0"

    # A busy receiver: the run sleeps and tries again, twice, then fails with the answer.
    await _lead(client, owner, "hook-2")
    assert await _drain(worker) == 1
    waiting = (await _runs(client, owner.headers, workflow))[0]
    assert waiting["status"] == "waiting", waiting
    assert waiting["steps"][-1]["status"] == "waiting"
    assert "answered HTTP 503" in waiting["steps"][-1]["detail"]
    assert "(try 2 of 3)" in waiting["steps"][-1]["detail"]
    for _ in range(2):
        await _sql(
            admin_engine,
            "UPDATE automation_executions SET wake_at = now() - interval '1 second' WHERE id = :id",
            id=int(waiting["id"]),
        )
        assert await _drain(worker) == 1
    failed = (await _runs(client, owner.headers, workflow))[0]
    assert failed["status"] == "failed", failed
    assert [s["status"] for s in failed["steps"]] == ["failed"]
    assert failed["error"] == "Step 1 failed: hooks.example.com answered HTTP 503."
    assert len(calls) == 4 and lead

    # A name that points inside the company's network is refused when the run gets there.
    inside = await _flow(
        client,
        owner.headers,
        "Inside",
        {"type": "lead_created"},
        [_step("hook", "call_webhook", {"url": "https://inside.example.com/hook"})],
    )
    await client.post(f"/v1/business/automations/{workflow}/off", headers=owner.headers)
    await _lead(client, owner, "hook-3")
    assert await _drain(worker) == 1
    [refused] = await _runs(client, owner.headers, inside)
    assert refused["status"] == "failed"
    assert "private or local network" in refused["error"]
    assert len(calls) == 4


# --- Update the deal -----------------------------------------------------------------------------


async def test_update_the_deal_goes_through_the_deal_service_as_the_publisher(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    rep = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    priya = await _member(client, owner, "priya@example.com")
    workflow = await _flow(
        client,
        owner.headers,
        "Proposal sent",
        {"type": "deal_stage_changed", "fromStage": "new", "stage": "proposal"},
        [
            _step(
                "deal",
                "update_deal",
                {
                    "closeInDays": 7,
                    "amount": "150000",
                    "nextStep": "Chase {{lead.name}} for the PO",
                    "ownerId": priya["user_id"],
                },
            )
        ],
    )
    deal = await _deal(client, owner.headers, "upd-1")
    other = await _deal(client, owner.headers, "upd-2")
    await _move(client, owner.headers, other, "qualified")
    await _move(client, owner.headers, other, "proposal")  # From Qualified: not this workflow's.
    await _move(client, owner.headers, deal, "proposal")
    assert await _drain(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["status"] == "completed", run
    assert run["steps"][0]["detail"].startswith("Changed the deal: close date ")
    assert "value ₹1,50,000" in run["steps"][0]["detail"]
    shown = (await client.get(f"/v1/deals/{deal}", headers=owner.headers)).json()
    assert shown["amount"] == "150000.00" and shown["nextStep"] == "Chase Buyer upd-1 for the PO"
    assert shown["ownerId"] == priya["user_id"] and shown["expectedCloseAt"] is not None
    history = await _sql(
        admin_engine,
        "SELECT field FROM crm_deal_history WHERE deal_id = :id ORDER BY id",
        id=int(deal),
    )
    assert {"amount", "close_date", "next_step", "owner"} <= {row[0] for row in history}
    owner_id = (await client.get("/v1/me", headers=owner.headers)).json()["user"]["id"]
    audited = await _sql(
        admin_engine,
        "SELECT user_id FROM audit_log WHERE action = 'deal.updated' "
        "AND details->>'deal_id' = :id ORDER BY id DESC LIMIT 1",
        id=deal,
    )
    assert str(audited[0][0]) == owner_id
    # Priya is told the lead is hers, as when it is handed over on the screen.
    assert [n["kind"] for n in await _bell(client, rep)] == ["lead_assigned"]

    # A manager cannot publish a hand-over to someone outside his team.
    refused = await client.post(
        "/v1/business/automations",
        headers=manager,
        json={
            "name": "Hand over",
            "trigger": {"type": "deal_won"},
            "actions": [_step("deal", "update_deal", {"ownerId": priya["user_id"]})],
        },
    )
    published = await client.post(
        f"/v1/business/automations/{refused.json()['id']}/publish", headers=manager, json={}
    )
    assert published.status_code == 422
    assert published.json()["error"]["code"] in ("outside_team", "publisher_cannot")


async def test_two_workflows_moving_each_others_stage_stop_after_a_few_rounds(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    ping = await _flow(
        client,
        owner.headers,
        "Ping",
        {"type": "deal_stage_changed", "stage": "qualified"},
        [_step("deal", "update_deal", {"stage": "proposal"})],
    )
    pong = await _flow(
        client,
        owner.headers,
        "Pong",
        {"type": "deal_stage_changed", "stage": "proposal"},
        [_step("deal", "update_deal", {"stage": "qualified"})],
    )
    deal = await _deal(client, owner.headers, "loop-1")
    await _move(client, owner.headers, deal, "qualified")
    assert await _drain(worker) == 3
    runs = await _runs(client, owner.headers, ping) + await _runs(client, owner.headers, pong)
    assert len(runs) == 3 and {r["status"] for r in runs} == {"completed"}


# --- Approvals in the bell -----------------------------------------------------------------------


async def test_approvers_are_told_in_the_bell_and_it_opens_the_approval(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    workflow = await _flow(
        client,
        manager,
        "Discount check",
        {"type": "lead_created"},
        [
            _step("ok", "approval", {}, module="business"),
            _step("tag", "add_tag", {"tagName": "approved"}),
        ],
    )
    lead = await _lead(client, owner, "appr-1")
    # In the pool, so within the manager's reach.
    await _sql(admin_engine, "UPDATE leads SET owner_id = NULL WHERE id = :id", id=int(lead["id"]))
    assert await _drain(worker) == 1
    [run] = await _runs(client, manager, workflow)
    assert run["status"] == "pending_approval", run
    [asked] = [n for n in await _bell(client, owner.headers) if n["kind"] == "workflow_approval"]
    assert asked["title"] == "Waiting for your approval: Discount check"
    assert asked["link"] == f"/automations?workspace=business&approve={run['id']}#approvals"
    # The manager cannot approve, so the bell does not ask him.
    assert [n for n in await _bell(client, manager) if n["kind"] == "workflow_approval"] == []


async def test_an_approver_outside_business_management_is_sent_where_they_can_approve(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(
        client, await invite(client, mailbox, owner, "kavya@example.com", "agent")
    )
    kavya = await _member(client, owner, "kavya@example.com")
    given = await client.put(
        f"/v1/members/{kavya['id']}/workspace-access",
        headers=owner.headers,
        json={"permissions": ["approvals:manage"]},
    )
    assert given.status_code == 200, given.text
    workflow = await _flow(
        client,
        owner.headers,
        "Big lead check",
        {"type": "lead_created"},
        [
            _step("ok", "approval", {}, module="business"),
            _step("tag", "add_tag", {"tagName": "ok"}),
        ],
    )
    await _lead(client, owner, "appr-out-1")
    assert await _drain(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)

    def link(bell: list[dict[str, Any]]) -> str:
        [asked] = [n for n in bell if n["kind"] == "workflow_approval"]
        return str(asked["link"])

    # Business Management is not hers, so her link opens the run in CRM & Sales, which she opens
    # and the workflow works in; the Owner's still opens it in Business Management.
    assert link(await _bell(client, agent)) == (
        f"/automations?workspace=crm-sales&approve={run['id']}#approvals"
    )
    assert link(await _bell(client, owner.headers)) == (
        f"/automations?workspace=business&approve={run['id']}#approvals"
    )
    # There she sees the run waiting and can approve it.
    waiting = await client.get(
        "/v1/business/automations/executions?status=pending_approval", headers=agent
    )
    assert waiting.status_code == 200, waiting.text
    assert [r["id"] for r in waiting.json()] == [run["id"]]


async def test_a_decided_approval_stops_waiting_for_every_approver(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "shalini@example.com", "admin")
    )
    workflow = await _flow(
        client,
        owner.headers,
        "Discount check",
        {"type": "lead_created"},
        [_step("ok", "approval", {}, module="business")],
    )
    await _lead(client, owner, "appr-2")
    assert await _drain(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)

    async def waiting_for(headers: dict[str, str]) -> tuple[int, int, int]:
        bell = [n for n in await _bell(client, headers) if n["kind"] == "workflow_approval"]
        unread = (await client.get("/v1/notifications/unread", headers=headers)).json()
        notices = (await client.get("/v1/business/automation-notices", headers=headers)).json()
        asked = [n for n in notices if n["kind"] == "approval" and n["executionId"] == run["id"]]
        return sum(not n["read"] for n in bell), unread["unreadEvents"], len(asked)

    before = await waiting_for(admin)
    assert before[0] == 1 and before[2] == 1
    turned = await client.post(
        f"/v1/business/automations/executions/{run['id']}/reject",
        headers=owner.headers,
        json={"reason": "Not now"},
    )
    assert turned.status_code == 200, turned.text
    # The Owner decided; the admin's bell and Workflows notice no longer wait for her.
    assert await waiting_for(admin) == (0, before[1] - 1, 0)
    assert (await waiting_for(owner.headers))[::2] == (0, 0)


async def test_a_workflow_sends_only_what_its_maker_may_see(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def receive(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200)

    async def lookup(host: str, port: int) -> list[str]:
        return [PUBLIC]

    monkeypatch.setattr(webhooks, "TRANSPORT", httpx.MockTransport(receive))
    monkeypatch.setattr(webhooks, "RESOLVE", lookup)
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "manager")
    hidden = await client.put(
        f"/v1/field-access/{role}",
        headers=owner.headers,
        json={"fields": {"amount": "hidden", "phone": "hidden"}},
    )
    assert hidden.status_code == 200, hidden.text
    deal = await _deal(client, manager, "hook-hidden", amount="345678.90")
    for name, headers in (("Mine", manager), ("Owner's", owner.headers)):
        await _flow(
            client,
            headers,
            name,
            {"type": "deal_stage_changed"},
            [_step("hook", "call_webhook", {"url": f"https://hooks.example.com/{name[0]}"})],
        )
    await _move(client, owner.headers, deal, "proposal")
    assert await _drain(worker) == 2
    got = {r.url.path: json.loads(r.content)["record"] for r in calls}
    # The manager's workflow sends the deal without its value and the lead without its phone.
    assert "amount" not in got["/M"]["deal"] and "phone" not in got["/M"]["lead"]
    assert got["/M"]["deal"]["name"] == "Order hook-hidden"
    assert "345678" not in json.dumps(got["/M"])
    # The Owner's own workflow still sends everything.
    assert got["/O"]["deal"]["amount"] == "₹3,45,678.90" and got["/O"]["lead"]["phone"]


async def test_a_deal_step_without_a_stage_keeps_why_a_lost_deal_was_lost(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "After a loss",
        {"type": "deal_lost"},
        [_step("next", "update_deal", {"nextStep": "Ask what would bring them back"})],
    )
    deal_id = await _deal(client, owner.headers, "lost-why")
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    lost = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={
            "name": deal["name"],
            "amount": deal["amount"],
            "stage": "lost",
            "lostCategory": "price",
            "lostReason": "Our quote was 20% above theirs",
            "version": deal["version"],
        },
    )
    assert lost.status_code == 200, lost.text
    await _drain(worker)
    [run] = await _runs(client, owner.headers, workflow)
    assert run["status"] == "completed", run
    assert (
        run["steps"][0]["detail"] == "Changed the deal: next step “Ask what would bring them back”"
    )
    kept = await _sql(
        admin_engine,
        "SELECT stage, lost_category, lost_reason, next_step FROM deals WHERE id = :id",
        id=int(deal_id),
    )
    assert tuple(kept[0]) == (
        "lost",
        "price",
        "Our quote was 20% above theirs",
        "Ask what would bring them back",
    )
