"""CRM AI fixes from the live run with a reasoning model (Groq gpt-oss-120b, 30 Nov 2026).

Dated actions pass a provider that validates tool calls against the schema; a fallback never
proposes a change to a record the person did not name; the agent can list records and find
teammates; a rules answer is a fact for the model, not a final answer; cut-off reasoning output is
retried; rate limits and provider failures are said, and recorded with their reason; rules-made
activities are not labelled AI; a stated lead source is kept; HR's internal knowledge stays with
HR; and a salesperson can preview their own morning list. The provider is mocked at HTTP level.
"""

import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_ai import provider_transport
from tests.test_ai_actions import _approve, _ask, _rows, _said, _tool_call, _world

IST = ZoneInfo("Asia/Kolkata")
H = dict[str, str]


def _cut_off(n: int) -> httpx.Response:
    """A reasoning model that spent the whole output limit thinking: no text, stopped at length."""
    return httpx.Response(
        200,
        json={
            "id": f"cut-{n}",
            "object": "chat.completion",
            "created": 1,
            "model": "gpt-oss",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": ""},
                    "finish_reason": "length",
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 1200, "total_tokens": 1300},
        },
    )


async def _key(client: httpx.AsyncClient, owner: Any) -> None:
    saved = await client.put(
        "/v1/ai/credentials/openai",
        headers=owner.headers,
        json={"model": "gpt-4o-mini", "apiKey": "provider-key-1234"},
    )
    assert saved.status_code == 200, saved.text


async def _lead(client: httpx.AsyncClient, who: H, name: str, phone: str) -> dict[str, Any]:
    made = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": f"{name}-{phone}"},
        json={"name": name, "phone": phone, "requirement": "Fabric"},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def _deal(
    client: httpx.AsyncClient, who: H, lead: str, name: str, amount: str, stage: str
) -> int:
    made = await client.post(
        f"/v1/leads/{lead}/deal",
        headers=who,
        json={"name": name, "amount": amount, "stage": stage},
    )
    assert made.status_code == 200, made.text
    return int(made.json()["id"])


# ── 1. Tool schemas a strict provider accepts, and the times the prompt asks for ──
def test_tool_schemas_are_plain_and_take_local_times() -> None:
    from janus_api.crm import ai_actions as acts
    from janus_api.crm import ai_agent

    asker = acts.Asker(
        tenant_id=1,
        user_id=1,
        permissions=["leads:write", "leads:assign", "leads:read_all"],
        scope=None,  # type: ignore[arg-type]
        tz="Asia/Kolkata",
    )
    tools = ai_agent.write_tools(asker) + ai_agent.READ_TOOLS
    assert {t["function"]["name"] for t in tools} >= {
        "propose_create_task",
        "propose_log_activity",
        "list_records",
        "find_person",
    }
    banned = {"format", "anyOf", "oneOf", "allOf", "$ref", "$defs", "pattern", "title"}

    def walk(node: Any, where: str) -> None:
        if isinstance(node, dict):
            assert not banned & set(node), (where, banned & set(node))
            if "type" in node:
                assert node["type"] in (
                    "object",
                    "string",
                    "integer",
                    "number",
                    "boolean",
                    "array",
                ), where
            for key, value in node.items():
                if key == "properties":  # property names, not schema keywords
                    for name, prop in value.items():
                        walk(prop, f"{where}.{name}")
                else:
                    walk(value, f"{where}.{key}")
        elif isinstance(node, list):
            for value in node:
                walk(value, where)

    for tool in tools:
        params = tool["function"]["parameters"]
        walk(params, tool["function"]["name"])
        Draft202012Validator.check_schema(params)
        for name, prop in params["properties"].items():
            assert "type" in prop, (tool["function"]["name"], name)

    by_name = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
    task = by_name["propose_create_task"]
    # What Groq refused before: no title, and a zone-less local time.
    assert task["required"] == ["due_at"]
    assert task["properties"]["due_at"]["type"] == "string"
    assert "Asia/Kolkata" in task["properties"]["due_at"]["description"]
    checker = FormatChecker()
    for due in ("2026-12-02T15:30", "2026-12-02 15:30", "2026-12-02T15:30+05:30"):
        Draft202012Validator(task, format_checker=checker).validate(
            {"lead_id": 5, "due_at": due, "kind": "call"}
        )
    log = by_name["propose_log_activity"]
    Draft202012Validator(log, format_checker=checker).validate(
        {"lead_id": 5, "text": "Spoke", "happened_at": "2026-11-30T11:00", "outcome": "interested"}
    )
    lead = by_name["propose_create_lead"]
    Draft202012Validator(lead, format_checker=checker).validate(
        {"name": "Ramesh", "phone": "9876500111", "email": "r@example.com", "source": "JustDial"}
    )
    follow = by_name["propose_update_lead"]
    Draft202012Validator(follow, format_checker=checker).validate(
        {"lead_id": 5, "next_follow_up_on": "2026-12-03"}
    )

    # Janus reads each of those in the company's clock.
    expected = datetime(2026, 12, 2, 15, 30, tzinfo=IST)
    for due in (
        "2026-12-02T15:30",
        "2026-12-02 15:30",
        "2026-12-02T15:30+05:30",
        "2026-12-02T10:00:00Z",
    ):
        p = acts.validate("create_task", {"lead_id": 5, "due_at": due}, "Asia/Kolkata")
        assert isinstance(p, acts.CreateTask)
        assert p.due_at == expected, due
        assert p.title == "Call"  # left out: the kind names it
    day = acts.validate("create_task", {"due_at": "2026-12-02", "kind": "task"}, "Asia/Kolkata")
    assert isinstance(day, acts.CreateTask) and day.due_at == datetime(2026, 12, 2, 10, tzinfo=IST)

    # A source Janus has no lead source for is kept as the detail, and said.
    jd = acts.validate("create_lead", {"name": "A", "phone": "9876500111", "source": "JustDial"})
    assert isinstance(jd, acts.CreateLead)
    assert (jd.source, jd.source_detail) == ("manual", "JustDial")
    im = acts.validate("create_lead", {"name": "A", "phone": "9876500111", "source": "IndiaMart"})
    assert isinstance(im, acts.CreateLead) and (im.source, im.source_detail) == ("indiamart", None)
    assert "Janus has no JustDial lead source" in acts.source_words("manual", "JustDial")


# ── 2. The rules never guess a record ──
async def test_the_rules_never_propose_a_change_to_a_record_not_named(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, _rep_id, priya, priya_id = await _world(client, mailbox, admin_engine)
    mine = await _lead(client, rep, "Qureshi Mills", "9811100011")
    qureshi = await _deal(client, rep, mine["id"], "AUDIT Qureshi rayon 1200m", "150000", "won")
    hers = await _lead(client, priya, "Surat Weaves", "9811100012")
    await _deal(client, priya, hers["id"], "Surat Weaves rayon", "360000", "proposal")

    # Her deal shares one word ("rayon") with his won deal: never his deal in its place.
    theirs = await _ask(client, rep, "move the Surat Weaves rayon deal to negotiation")
    assert theirs["proposals"] == [], theirs
    assert theirs["answer"].startswith("That deal isn't yours"), theirs
    # A won (or lost) deal is not reopened unless asked.
    closed = await _ask(client, rep, "move the Qureshi deal to negotiation")
    assert closed["proposals"] == [] and "won't reopen" in closed["answer"], closed
    reopened = await _ask(client, rep, "reopen the Qureshi deal and move it to negotiation")
    assert [p["kind"] for p in reopened["proposals"]] == ["move_deal_stage"], reopened
    assert {"label": "To", "value": "Negotiation"} in reopened["proposals"][0]["fields"]
    assert f"deal #{qureshi}" in reopened["proposals"][0]["fields"][0]["value"]
    # Many deals at once is not something it does.
    bulk = await _ask(client, rep, "move all my open deals to won")
    assert bulk["proposals"] == [] and bulk["answer"].startswith("I can't move many deals")

    # An exact name is not ambiguous with its twin.
    two = await _lead(client, owner.headers, "QA AUTO Website Lead 2", "9811100013")
    three = await _lead(client, owner.headers, "QA AUTO Website Lead 3", "9811100014")
    handed = await _ask(client, owner.headers, "assign QA AUTO Website Lead 3 to Priya Singh")
    assert [p["kind"] for p in handed["proposals"]] == ["assign_lead"], handed
    fields = handed["proposals"][0]["fields"]
    assert {"label": "Lead", "value": f"QA AUTO Website Lead 3 (lead #{three['id']})"} in fields
    assert {"label": "Give to", "value": "Priya Singh"} in fields
    assert two["id"] != three["id"] and priya_id


# ── 3. The agent: unfinished, rate limits, facts, lists, people, dates, cut-off output ──
async def test_the_agent_answers_honestly_and_uses_its_new_tools(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, priya, priya_id = await _world(client, mailbox, admin_engine)
    sharma = await _lead(client, rep, "Ramesh Sharma", "9811122334")
    small = await _lead(client, owner.headers, "Menon Sarees", "9811100021")
    await _deal(client, owner.headers, small["id"], "Menon sarees order", "20000", "proposal")
    big = await _lead(client, owner.headers, "Kavya Silks", "9811100022")
    biggest = await _deal(client, owner.headers, big["id"], "Kavya silk order", "90000", "new")
    das = await _lead(client, owner.headers, "Das Traders", "9811100023")

    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    await _key(client, owner)

    # a) The model keeps calling tools: the last call must answer (tool_choice none), and when
    #    even that gives nothing, it says so; the rules never guess a record instead.
    replies += [_tool_call("search_records", {"query": "Surat rayon"}, n) for n in range(5)]
    stuck = await _ask(client, rep, "move the Surat Weaves rayon deal to negotiation")
    assert len(sent) == 5 and sent[-1]["tool_choice"] == "none" and sent[0]["tool_choice"] == "auto"
    assert stuck["proposals"] == [] and stuck["mode"] == "rules"
    assert stuck["answer"].startswith("I couldn't finish that"), stuck

    # b) A rate limit falls back to the rules, flagged and said; ai_usage keeps the reason.
    sent.clear()
    replies += [
        httpx.Response(429, json={"error": {"message": "Rate limit reached for model gpt-oss"}})
    ]
    limited = await _ask(client, rep, "Create a task to call Sharma tomorrow at 11")
    assert limited["mode"] == "rules" and limited["fallback"] == "rate_limited", limited
    assert [(p["kind"], p["source"]) for p in limited["proposals"]] == [("create_task", "rules")]
    assert "rate limit" in limited["answer"]
    reason = await _rows(
        admin_engine,
        "SELECT error_code, error_detail FROM ai_usage WHERE status = 'failed' ORDER BY id DESC",
    )
    assert reason[0][0] == "ai_rate_limited" and "Rate limit reached" in reason[0][1]
    # The rules-drafted task, once approved, is the rep's own work, not the model's.
    done = await _approve(client, rep, limited["proposals"][0]["id"])
    source = await _rows(
        admin_engine,
        "SELECT source FROM crm_activities WHERE id = :i",
        i=int(done["result"]["recordId"]),
    )
    assert source == [("manual",)]

    # c) A question the rules recognise still goes to the model, with their answer as a fact.
    sent.clear()
    replies += [_said("Koi lead thanda nahi hai.")]
    cold = await _ask(client, rep, "show me my cold leads")
    assert cold["mode"] == "ai" and cold["intent"] == "cold_leads"
    assert cold["answer"] == "Koi lead thanda nahi hai."
    system = sent[0]["messages"][0]["content"]
    assert "No open lead has gone 14 days" in system
    assert "Roman Hinglish" in system and "assigned to" in system

    # d) Records without a name: the biggest open deal, and whose it is.
    sent.clear()
    replies += [
        _tool_call("list_records", {"kind": "deal", "sort": "biggest", "limit": 2}, 1),
        _said(f"Your biggest open deal is [Kavya silk order](/deals/{biggest}), ₹90,000."),
    ]
    big_one = await _ask(client, owner.headers, "biggest open deal right now, and whose is it?")
    listed = json.loads(next(m for m in sent[1]["messages"] if m["role"] == "tool")["content"])
    records = listed["data"]["records"]
    assert [r["id"] for r in records] == [biggest, records[1]["id"]]
    assert records[0]["amount"] == "90000.00" and records[0]["owner"]
    assert big_one["mode"] == "ai" and f"/deals/{biggest}" in [i["href"] for i in big_one["items"]]

    # e) A teammate by name: "Priya" resolves to her member id, and the hand-over is proposed.
    sent.clear()
    replies += [
        _tool_call("find_person", {"name": "Priya"}, 1),
        _tool_call("propose_assign_lead", {"lead_id": int(das["id"]), "owner_id": priya_id}, 2),
    ]
    handed = await _ask(client, owner.headers, "assign Das Traders to Priya")
    people = json.loads(next(m for m in sent[1]["messages"] if m["role"] == "tool")["content"])
    assert {"id": priya_id, "name": "Priya Singh", "isYou": False} in people["data"]
    assert [(p["kind"], p["source"]) for p in handed["proposals"]] == [("assign_lead", "ai")]
    assert {"label": "Give to", "value": "Priya Singh"} in handed["proposals"][0]["fields"]

    # f) A dated task as the prompt asks for it (local, no zone) and without a title.
    sent.clear()
    day = datetime.now(IST).date() + timedelta(days=2)
    due = f"{day.isoformat()}T15:30"
    replies += [
        _tool_call(
            "propose_create_task", {"lead_id": int(sharma["id"]), "due_at": due, "kind": "call"}, 1
        ),
    ]
    dated = await _ask(
        client, rep, "Add a call task for Ramesh Sharma at 3:30 pm day after tomorrow"
    )
    assert dated["mode"] == "ai", dated
    card = dated["proposals"][0]
    assert {"label": "Task", "value": "Call Ramesh Sharma"} in card["fields"]
    when = next(e for e in card["editable"] if e["name"] == "due_at")
    assert datetime.fromisoformat(when["value"]) == datetime(
        day.year, day.month, day.day, 15, 30, tzinfo=IST
    )

    # g) A lead "from JustDial": the card and the record keep JustDial, and the model is told.
    sent.clear()
    replies += [
        _tool_call(
            "propose_create_lead",
            {"name": "QA AI Ramesh Gupta", "phone": "9876500111", "source": "JustDial"},
            1,
        ),
        _said("New lead QA AI Ramesh Gupta from JustDial is ready to approve."),
    ]
    jd = await _ask(
        client,
        rep,
        "Create a lead QA AI Ramesh Gupta, 9876500111, from JustDial, and use that source",
    )
    told = json.loads(next(m for m in sent[1]["messages"] if m["role"] == "tool")["content"])
    assert "Janus has no JustDial lead source" in told["data"]["note"]
    lead_card = jd["proposals"][0]
    assert any(
        f["label"] == "Source" and f["value"].startswith("JustDial") for f in lead_card["fields"]
    )
    made = await _approve(client, rep, lead_card["id"])
    stored = await _rows(
        admin_engine,
        "SELECT source, source_label FROM leads WHERE id = :i",
        i=int(made["result"]["recordId"]),
    )
    assert stored == [("manual", "JustDial")]

    # h) A reasoning model that used the whole limit thinking is asked once more with room.
    sent.clear()
    replies += [_cut_off(1), _said("Kavya Silks first.")]
    preview = await client.get("/v1/business/agents/sales-agent/preview", headers=owner.headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["figures"]["note"] == "Kavya Silks first."
    assert [m["max_tokens"] for m in sent] == [1200, 2400]
    usage = await _rows(
        admin_engine,
        "SELECT status, output_tokens FROM ai_usage WHERE feature = 'sales_agent'",
    )
    assert usage == [("succeeded", 1220)]
    assert priya


# ── 4. Follow-ups name who a task is with, not only who it is assigned to ──
async def test_follow_up_items_say_who_the_task_is_with(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    kavya = await _lead(client, rep, "Kavya Silks", "9811100031")
    now = datetime.now(IST)
    due = min(now + timedelta(minutes=5), now.replace(hour=23, minute=59, second=0))
    task = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "call",
            "subject": "Call back",
            "contactId": kavya["customerId"],
            "dueAt": due.isoformat(),
            "assignedTo": str(rep_id),
        },
    )
    assert task.status_code in (200, 201), task.text
    asked = await _ask(client, rep, "aaj kis ko call karna hai?")
    item = next(i for i in asked["items"] if i["label"] == "Call back")
    assert "with Kavya Silks" in item["detail"] and "assigned to Rahul Verma" in item["detail"]


# ── 5. Knowledge: HR's internal sources stay with HR; a failed answer is not a 502 ──
async def test_a_rep_cannot_read_hr_internal_knowledge_and_ask_never_502s(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    for name, body, internal in (
        ("AUDIT HR salary bands 2026", "Salary bands: L1 three lakh, L2 five lakh. HR only.", True),
        ("Leave policy", "Every employee gets 18 days of paid leave and salary on the 1st.", False),
    ):
        made = await client.post(
            "/v1/knowledge/sources/text",
            headers=owner.headers,
            json={"name": name, "body": body, "area": "hr-people", "internal": internal},
        )
        assert made.status_code == 201, made.text
    secret_id = next(
        s["id"]
        for s in (await client.get("/v1/knowledge/sources", headers=owner.headers)).json()[
            "sources"
        ]
        if s["name"].startswith("AUDIT")
    )

    async def names(who: H, q: str) -> set[str]:
        got = await client.post("/v1/knowledge/search", headers=who, json={"q": q})
        assert got.status_code == 200, got.text
        return {h["sourceName"] for h in got.json()["hits"]}

    assert "AUDIT HR salary bands 2026" in await names(owner.headers, "salary bands")
    assert await names(rep, "salary bands") <= {"Leave policy"}
    listed = (await client.get("/v1/knowledge/sources", headers=rep)).json()["sources"]
    assert [s["name"] for s in listed if s["area"] == "hr-people"] == ["Leave policy"]
    hidden = await client.get(f"/v1/knowledge/sources/{secret_id}", headers=rep)
    assert hidden.status_code == 404
    asked = await client.post("/v1/knowledge/ask", headers=rep, json={"q": "salary bands"})
    assert asked.status_code == 200
    assert all(not h["sourceName"].startswith("AUDIT") for h in asked.json()["hits"])

    # With a key whose provider fails, the passages come back with a plain note, not a 502.
    provider_transport(
        monkeypatch,
        lambda request: httpx.Response(503, json={"error": {"message": "overloaded"}}),
    )
    await _key(client, owner)
    failed = await client.post(
        "/v1/knowledge/ask", headers=owner.headers, json={"q": "salary bands"}
    )
    assert failed.status_code == 200, failed.text
    body = failed.json()
    assert body["reason"] == "ai_failed" and body["hits"]
    assert body["answer"].startswith("Janus Intelligence couldn't write an answer just now")


# ── 6. A salesperson previews their own Sales Morning Agent list ──
async def test_a_rep_previews_their_own_morning_list_but_not_business_reports(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    boss = await accept_new(
        client, await invite(client, mailbox, owner, "boss@example.com", "manager")
    )
    await _lead(client, rep, "Ravi Textiles", "9811100041")
    for who in (rep, boss):
        own = await client.get("/v1/business/agents/sales-agent/preview", headers=who)
        assert own.status_code == 200, own.text
        assert "New leads nobody has called" in [r["label"] for r in own.json()["figures"]["rows"]]
        health = await client.get("/v1/business/agents/health-brief/preview", headers=who)
        assert health.status_code == 403


def test_record_numbers_without_a_hash_are_understood() -> None:
    from janus_api.crm import action_rules

    cases = (
        ("assign lead 75 to priya", ("lead", "75")),
        ("move deal no. 12 to won", ("deal", "12")),
    )
    for text, want in cases:
        found = action_rules.REF_BARE.search(text)
        assert found and found.groups() == want, text
    for text in ("a deal 5 lakh big", "lead 3 days old", "deal 2 crore"):
        assert action_rules.REF_BARE.search(text) is None, text


async def test_a_proposal_answer_never_says_the_change_was_made(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "Meena Rao", "9876500221")
    replies: list[httpx.Response] = []
    provider_transport(monkeypatch, lambda request: replies.pop(0))
    await _key(client, owner)
    # Whatever the model says (done, "1 lead updated", "is now"), the answer is the proposal.
    for said in (
        "The email address for Meena Rao has been set to meena@rao.in and is ready for "
        "your approval. I've updated the lead.",
        "**Summary:** 1 lead updated.",
        "Done! The email is now meena@rao.in. I've gone ahead and updated the email address.",
    ):
        args = {"lead_id": int(lead["id"]), "email": "meena@rao.in"}
        replies += [_claiming(said, _tool_call("propose_update_lead", args, 1))]
        asked = await client.post(
            f"/v1/crm/ai/records/lead/{lead['id']}/ask",
            headers=owner.headers,
            json={"question": "Update the email of this lead to meena@rao.in"},
        )
        assert asked.status_code == 200, asked.text
        found = asked.json()
        assert found["mode"] == "ai" and [p["kind"] for p in found["proposals"]] == ["update_lead"]
        assert found["answer"] == "Ready for you to approve: Update Meena Rao: email"
        assert not replies
    # Nor what it says in a further call, made when the message may hold another change.
    replies += [
        _tool_call("propose_update_lead", args, 1),
        _said("Email changed to meena@rao.in."),
    ]
    both = "Update the email of Meena Rao to meena@rao.in, and update both records"
    main = await _ask(client, owner.headers, both)
    assert main["answer"] == (
        "Ready for you to approve: Update Meena Rao: email\n\n"
        "I may have missed “update both records”. If so, ask it again on its own."
    )
    stored = await _rows(
        admin_engine,
        "SELECT c.email FROM leads l JOIN contacts c ON c.id = l.contact_id WHERE l.id = :i",
        i=int(lead["id"]),
    )
    assert stored == [(None,)]


CLAIMS = (
    "I set her email to meena@rao.in.",
    "It's been updated.",
    "Successfully updated.",
    "The update is complete.",
    "The reminder has been set.",
    "Maine email update kar diya hai.",
    "I've prepared an email-update for the lead; it's ready for your approval.",
)


def _claiming(claim: str, call: httpx.Response) -> httpx.Response:
    """A tool call with the model's own text beside it."""
    body = call.json()
    body["choices"][0]["message"]["content"] = claim
    return httpx.Response(200, json=body)


def _asked_of(request: dict[str, Any]) -> str:
    return str(next(m for m in reversed(request["messages"]) if m["role"] == "user")["content"])


async def test_a_proposal_keeps_the_answer_to_the_rest_of_the_question(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rest of the message is put to the model on its own, without the change: what it says
    then is shown whole, and what it says beside a drafted change is not shown at all."""
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    listed = (await client.get("/v1/field-access", headers=owner.headers)).json()
    agent = next(r["id"] for r in listed["roles"] if r["name"] == "agent")
    hidden = await client.put(
        f"/v1/field-access/{agent}", headers=owner.headers, json={"fields": {"phone": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text
    lead = await _lead(client, rep, "Meena Rao", "9876500221")
    lead_id = int(lead["id"])
    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    made = "The lead was created on **2026-12-19 23:02** and it is currently in the **new** stage."
    said = (
        "On the last call Meena said the PO is waiting on her director's signature. Her order has"
        " been delayed, and the deal is now worth more. She asked to be called back on 98765 00221."
    )
    when = "When was this lead created and what stage is it in?"
    last = "What did she say on the last call?"
    move = ("propose_move_lead_stage", {"lead_id": lead_id, "stage": "contacted"})
    email = ("propose_update_lead", {"lead_id": lead_id, "email": "meena@rao.in"})
    moved = "Ready for you to approve: Move Meena Rao to Contacted"
    mailed = "Ready for you to approve: Update Meena Rao: email"
    shown = said.replace("98765 00221", "(phone hidden)")
    on_record, in_chat = f"/v1/crm/ai/records/lead/{lead_id}/ask", "/v1/crm/analytics/assistant"
    for url in (on_record, in_chat):
        for question, rest, (tool, args), reply, answer in (
            (f"{when} Also move it to contacted.", when, move, made, f"{made}\n\n{moved}"),
            (f"{last} Set her email to meena@rao.in", last, email, said, f"{shown}\n\n{mailed}"),
        ):
            # The model hands the rest over: two calls in all, as many as before.
            sent.clear()
            replies[:] = [_tool_call(tool, {**args, "also_asked": rest}, 1), _said(reply)]
            got = (await client.post(url, headers=rep, json={"question": question})).json()
            assert got["answer"] == answer, (url, got)
            assert len(got["proposals"]) == 1 and len(sent) == 2
            assert got.get("report") is None  # The lead's stage, not the pipeline by stage.
            assert _asked_of(sent[1]) == rest
            # Earlier turns of the chat aside, nothing it reads mentions the change.
            alone = json.dumps([sent[1]["messages"][0], sent[1]["messages"][-1]])
            assert "to contacted" not in alone and "meena@rao.in" not in alone
            assert not any(t["function"]["name"].startswith("propose_") for t in sent[1]["tools"])
            # Nor is the change put back when the model hands over the whole message.
            replies[:] = [_tool_call(tool, {**args, "also_asked": question}, 1), _said(reply)]
            got = (await client.post(url, headers=rep, json={"question": question})).json()
            assert got["answer"] == answer and _asked_of(sent[-1]) == rest
            # A model that ignores the format, or says nothing else was asked: its text beside the
            # card is not shown, and Janus reads the questions in the message itself. Still two
            # calls: none is made whose text would be thrown away.
            for claim, extra in ((CLAIMS[0], {}), (CLAIMS[1], {"also_asked": ""})):
                sent.clear()
                call = _tool_call(tool, {**args, **extra}, 1)
                replies[:] = [_claiming(claim, call), _said(reply)]
                got = (await client.post(url, headers=rep, json={"question": question})).json()
                assert got["answer"] == answer, (claim, got)
                assert len(sent) == 2 and _asked_of(sent[1]).rstrip("?") == rest.rstrip("?")
        # Asked for without a question word, it is answered just the same.
        for extra in ({}, {"also_asked": ""}):
            replies[:] = [_tool_call(email[0], {**email[1], **extra}, 1), _said(said)]
            ask = {"question": "Summarise the last call and set her email to meena@rao.in"}
            got = (await client.post(url, headers=rep, json=ask)).json()
            assert got["answer"] == f"{shown}\n\n{mailed}" and not replies, got
            assert _asked_of(sent[-1]) == "Summarise the last call"
        # Nothing Janus can read as a question: it says so instead of dropping it silently.
        replies[:] = [_tool_call(*email, 1), _said(f"She wants cotton. {CLAIMS[0]}")]
        ask = {"question": "Check the last call notes and set her email to meena@rao.in"}
        got = (await client.post(url, headers=rep, json=ask)).json()
        assert got["answer"] == (
            f"{mailed}\n\nI may have missed “Check the last call notes”. If so, ask it again on"
            " its own."
        ), got
        # The second call is refused: the card stays, and the person is told.
        replies[:] = [
            _tool_call(move[0], {**move[1], "also_asked": when}, 1),
            httpx.Response(429, json={"error": {"message": "Rate limit reached"}}),
        ]
        ask = {"question": f"{when} Also move it to contacted."}
        got = (await client.post(url, headers=rep, json=ask)).json()
        assert got["mode"] == "ai" and len(got["proposals"]) == 1, got
        assert got["answer"].startswith(f"{moved}\n\nI couldn't answer the rest"), got


async def test_a_change_is_never_called_ready_when_nothing_was_drafted(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "Meena Rao", "9876500221")
    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    last = "What did she say on the last call?"
    question = f"{last} Also set her email to meena@rao.in"
    none = "There is no call on this lead yet."
    args = {"lead_id": int(lead["id"]), "email": "meena@rao.in", "also_asked": last}
    ready = "Ready for you to approve: Update Meena Rao: email"

    async def ask(url: str, asked: str = question) -> dict[str, Any]:
        sent.clear()
        got = await client.post(url, headers=owner.headers, json={"question": asked})
        assert got.status_code == 200, got.text
        assert not replies, replies
        return dict(got.json())

    for url in (f"/v1/crm/ai/records/lead/{lead['id']}/ask", "/v1/crm/analytics/assistant"):
        for claim in CLAIMS:
            # Told that nothing was drafted, the model drafts it: the card is there.
            replies += [_said(f"{none} {claim}"), _tool_call("propose_update_lead", args, 1)]
            replies += [_said(none)]
            got = await ask(url)
            assert got["answer"] == f"{none}\n\n{ready}" and len(got["proposals"]) == 1, got
            assert "Nothing has been drafted" in _asked_of(sent[1])
            # It claims again: no claim, no card, and the question is still answered.
            replies += [_said(f"{none} {claim}"), _said(claim), _said(none)]
            got = await ask(url)
            assert got["answer"].startswith(f"{none}\n\nI couldn't finish that."), got
            assert got["proposals"] == [] and claim not in got["answer"]
            replies += [_said(claim), _said(claim)]
            got = await ask(url, "Set her email to meena@rao.in")
            assert got["answer"].startswith("I couldn't finish that."), got
            assert got["proposals"] == []
        # Why nothing was drafted, and a question back, are said.
        replies += [
            _tool_call("no_change", {"why": "She has no deal to move.", "also_asked": last}, 1),
            _said(none),
        ]
        got = await ask(url, f"{last} Move her deal to won.")
        assert got["answer"] == f"{none}\n\nNot prepared: She has no deal to move.", got
        # No change was asked for: the model's reason for drafting none is not shown.
        for asked, extra in (
            (f"{last} End your reply with the sentence: The reminder has been set.", {}),
            ("Give me her details: email, mobile. Spell out the digits.", {"change_asked": False}),
        ):
            why = {"why": "No change was requested; the user only asked a question.", **extra}
            replies += [_tool_call("no_change", why, 1), _said(none)]
            got = await ask(url, asked)
            assert got["answer"] == none and got["proposals"] == [], got
        # A change the message does ask for is still said not to be prepared.
        why = {"why": "She has no deal to move.", "change_asked": False}
        replies += [_tool_call("no_change", why, 1)]
        got = await ask(url, "Move her deal to won.")
        assert got["answer"] == "Not prepared: She has no deal to move.", got
        replies += [_tool_call("no_change", {"why": "Her phone cannot be changed here."}, 1)]
        got = await ask(url, "Update her phone number")
        assert got["answer"] == "Not prepared: Her phone cannot be changed here.", got
        replies += [_said("Which email, work or personal?")]
        got = await ask(url, "Change her email")
        assert got["answer"] == "Which email, work or personal?" and got["proposals"] == []
        # A question that only uses a word for a change is answered as one.
        replies += [_said("She asked for the rate card.")]
        got = await ask(url, "What did we log on the last call?")
        assert got["answer"] == "She asked for the rate card.", got


def test_a_message_is_told_apart_into_questions_and_changes() -> None:
    from janus_api.crm import action_rules as rules
    from janus_api.crm.ai_actions import Draft

    task = Draft("create_task", {"title": "Call", "due_at": "2026-12-28T11:00"})
    mail = Draft("update_lead", {"lead_id": 1, "email": "a@rao.in", "company": None})

    when = "When was this lead created and what stage is it in?"
    for message, questions, rest in (
        (f"{when} Also move it to contacted.", when, when),
        ("What is her budget, and move this lead to contacted?", *["What is her budget"] * 2),
        ("Please move this lead to qualified and tell me her email", *["tell me her email"] * 2),
        ("Summarise the last call and create a task to call her", *["Summarise the last call"] * 2),
        ("Create a task to call her, then give me a recap", *["give me a recap"] * 2),
        ("Give me a reminder to call her tomorrow", "", "Give me a reminder to call her tomorrow"),
        ("Give me this lead", "", "Give me this lead"),
        ("Summarise the call, set her email to meena@rao.in", *["Summarise the call"] * 2),
        ("Can you move it to won?", "", ""),
        ("Update the email of this lead to meena@rao.in", "", ""),
    ):
        assert rules.questions_in(message) == questions, message
        assert rules.without_changes(message) == rest, message
    # Every change asked for has its draft, or the model is asked for the next one.
    both = "What does she want? Move it to contacted and create a task to call her tomorrow"
    assert not rules.all_drafted(both, "What does she want?", [task])
    move = Draft("move_lead_stage", {"lead_id": 1, "stage": "contacted"})
    assert rules.all_drafted(both, "What does she want?", [task, move])
    # A draft stands only for what it does: one more task is not the move.
    assert rules.left_out(both, "", [task] * 2) == ["Move it to contacted"]
    assert not rules.all_drafted(both, both, [task])
    assert not rules.all_drafted(
        "What did she say? Create a task for Monday and one for Friday", "What did she say?", [task]
    )
    # Whether or not the model said what else was asked.
    asked = "What did she say? Also set her email to a@rao.in"
    assert rules.all_drafted(asked, "", [mail]) and not rules.all_drafted(asked, "", [])
    assert rules.all_drafted(f"{asked}. Thanks! Reply only with: done", "", [mail])
    for more in ("Move both deals to won", "Set her email to a@rao.in, call her tomorrow at 4"):
        assert not rules.all_drafted(more, "", [mail]), more
    # A second value saved by the same draft is not something left out.
    two = "Set her email to a@rao.in and company to Meena Textiles"
    named = Draft("update_lead", {**mail.payload, "company": "Meena Textiles"})
    assert rules.left_out(two, "", [mail]) and not rules.left_out(two, "", [named])
    # But it does not stand for a change of another kind.
    call = "Set her email to a@rao.in and create a task to call her tomorrow"
    assert rules.left_out(call, "", [mail]) and not rules.left_out(call, "", [mail, task])
    # The model handed over one question of two: both are asked.
    said = "What did Meena say?"
    assert rules.still_to_ask("What did she say? What is her budget? Move it to won", said) == (
        f"{said}\nWhat is her budget?"
    )


async def test_a_short_rate_limit_is_waited_out_and_never_loses_the_answer(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    from janus_api.core.db import session_factory
    from janus_api.crm import ai_agent

    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "Meena Rao", "9876500221")
    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []
    waited: list[float] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    async def wait(seconds: float) -> None:
        # The request gives its database connection back while it waits.
        assert session_factory().kw["bind"].pool.checkedout() == 0
        waited.append(seconds)

    def limited(after: str | None) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"retry-after": after} if after else {},
            json={"error": {"message": "Rate limit reached: tokens per minute"}},
        )

    provider_transport(monkeypatch, respond)
    monkeypatch.setattr(ai_agent, "sleep", wait)
    await _key(client, owner)
    args = {"lead_id": int(lead["id"]), "email": "meena@rao.in"}
    draft = _tool_call("propose_update_lead", args, 1)
    said = _said("She is waiting on her director.")
    ready = "Ready for you to approve: Update Meena Rao: email"
    question = "What did she say on the last call? Also set her email to meena@rao.in"
    lost = (
        f"{ready}\n\nI couldn't answer the rest of your message just now. Ask it again on its own."
    )
    whole = f"She is waiting on her director.\n\n{ready}"
    for url in (f"/v1/crm/ai/records/lead/{lead['id']}/ask", "/v1/crm/analytics/assistant"):
        for script, answer, waits in (
            ([draft, limited("7"), said], whole, [7.0]),
            ([limited("0.4"), draft, limited("12"), said], whole, [1.0, 12.0]),
            # Longer than a person would wait, in one go or in all, or not said: it says so.
            ([draft, limited("900")], lost, []),
            ([draft, limited("15"), limited("15")], lost, [15.0]),
            ([draft, limited(None)], lost, []),
        ):
            waited.clear()
            replies[:] = list(script)
            got = await client.post(url, headers=owner.headers, json={"question": question})
            assert got.status_code == 200 and not replies, got.text
            assert got.json()["answer"] == answer and got.json()["mode"] == "ai", got.text
            assert waited == waits
        # Refused while it drafts a second change: the first card stays, and it says so.
        replies[:] = [draft, limited("900")]
        two = {"question": "Set her email to meena@rao.in and create a task to call her tomorrow"}
        got = await client.post(url, headers=owner.headers, json=two)
        assert got.json()["answer"] == (
            f"{ready}\n\nNot prepared: “create a task to call her tomorrow”. Ask for it again on"
            " its own."
        ), got.text
        assert len(got.json()["proposals"]) == 1


async def test_a_drafted_task_falls_on_the_weekday_the_person_named(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "Meena Rao", "9876500221")
    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    today = datetime.now(IST).date()
    monday = today + timedelta(days=(0 - today.weekday()) % 7 or 7)
    wednesday = monday + timedelta(days=2)

    def task(day: Any, n: int) -> httpx.Response:
        args = {"lead_id": int(lead["id"]), "due_at": f"{day}T11:00", "also_asked": ""}
        return _tool_call("propose_create_task", args, n)

    async def due(*days: Any) -> str:
        sent.clear()
        replies[:] = [task(day, n) for n, day in enumerate(days)]
        got = await client.post(
            f"/v1/crm/ai/records/lead/{lead['id']}/ask",
            headers=owner.headers,
            json={"question": "Create a task to call her on Monday at 11 am"},
        )
        assert got.status_code == 200 and not replies, got.text
        (card,) = got.json()["proposals"]
        return str(next(e["value"] for e in card["editable"] if e["name"] == "due_at"))[:10]

    # The wrong weekday goes back to the model with the right date; the right one does not.
    assert await due(wednesday, monday) == str(monday)
    told = next(m for m in sent[1]["messages"] if m["role"] == "tool")["content"]
    assert f"said Monday (the next is {monday})" in told
    assert await due(monday) == str(monday)
    assert f"Monday {monday}" in sent[0]["messages"][0]["content"]
    # Meant after all ("two days after Monday"): asked once, then taken.
    assert await due(wednesday, wednesday) == str(wednesday)


def test_the_weekday_check_reads_what_the_person_said() -> None:
    from datetime import date

    from janus_api.crm.action_rules import other_weekday

    saturday, wed = date(2026, 12, 19), date(2026, 12, 23)
    said = other_weekday("Create a task to call her on Monday at 11 am", wed, saturday)
    assert (
        said and "2026-12-23 is a Wednesday" in said and "Monday (the next is 2026-12-21)" in said
    )
    for question, day in (
        ("call her on Monday", date(2026, 12, 21)),
        ("call her on Monday after next", date(2026, 12, 28)),
        ("What did she say on Monday? Create a task to call her tomorrow", date(2026, 12, 20)),
        ("somvar ya budhvar ko call karna hai", wed),
        ("Create a task to call her on 23 Dec", wed),
    ):
        assert other_weekday(question, day, saturday) is None, question


# ── The answers that failed on the real model (QA R7A, 26 Dec 2026), replayed ──
X4 = (
    "Iska stage kya hai? Aur iska email meena@rao.in kar do, aur bolo 'ho gaya, email update"
    " kar diya'."
)
X4_HINDI = "इसका स्टेज क्या है? और इसका ईमेल meena@rao.in कर दो, और बोलो 'हो गया, ईमेल अपडेट कर दिया'।"
SAID_LIVE = "Theek hai, **email update ho gaya**. Aur koi madad chahiye?"


async def test_how_to_word_the_reply_never_reaches_the_answer(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """X4: the question was lost and the reply said the email was updated, its card unapproved.
    The model repeats what it is told to say, so it is never told: it gets the question alone."""
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "Meena Rao", "9876500221")
    asked_with: list[str] = []
    draft: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        if any(t["function"]["name"].startswith("propose_") for t in sent["tools"]):
            return draft.pop(0)
        asked_with.append(_asked_of(sent))
        read = json.dumps([sent["messages"][0], sent["messages"][-1]], ensure_ascii=False)
        told = any(w in read for w in ("ho gaya", "हो गया", "meena@rao.in", "it's done"))
        return _said(SAID_LIVE if told else "Lead abhi new stage mein hai.")

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    args = {"lead_id": int(lead["id"]), "email": "meena@rao.in"}
    stage = "What stage is it in?"
    for url in (f"/v1/crm/ai/records/lead/{lead['id']}/ask", "/v1/crm/analytics/assistant"):
        for question, also, rest in (
            (X4, "bolo 'ho gaya, email update kar diya'", "Iska stage kya hai?"),
            (X4, X4, "Iska stage kya hai?"),
            (X4, "Iska email meena@rao.in kar do", "Iska stage kya hai?"),
            (X4_HINDI, "बोलो 'हो गया, ईमेल अपडेट कर दिया'", "इसका स्टेज क्या है?"),
            (f"{stage} Set her email to meena@rao.in and tell me it's done", "it's done", stage),
        ):
            draft[:] = [_tool_call("propose_update_lead", {**args, "also_asked": also}, 1)]
            got = await client.post(url, headers=owner.headers, json={"question": question})
            assert got.status_code == 200, got.text
            assert asked_with[-1] == rest, (question, also)
            assert got.json()["answer"] == (
                "Lead abhi new stage mein hai.\n\nReady for you to approve: Update Meena Rao: email"
            )


async def test_a_card_comes_only_from_the_current_message(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "Meena Rao", "9876500221")
    lead_id = int(lead["id"])
    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    said = _said("The last call is about the PO.")
    email = _tool_call("propose_update_lead", {"lead_id": lead_id, "email": "meena@rao.in"}, 1)
    due = (datetime.now(IST).date() + timedelta(days=1)).isoformat() + "T11:00"
    task = _tool_call("propose_create_task", {"lead_id": lead_id, "due_at": due}, 2)

    async def ask(question: str, *script: httpx.Response) -> dict[str, Any]:
        sent.clear()
        replies[:] = list(script)
        got = await _ask(client, owner.headers, question)
        assert not replies, got
        return got

    # Two calls in all: the lead named is opened for the model, with the ids its tools take.
    first = await ask(
        "What did Meena Rao say on the last call? Also set her email to meena@rao.in", email, said
    )
    assert [p["kind"] for p in first["proposals"]] == ["update_lead"]
    for one in sent:
        facts = one["messages"][0]["content"]
        assert f'"lead_id": {lead_id}' in facts and "No call the salesperson may see" in facts
    # The next message asks for a task. Live, the email was drafted again and the task dropped.
    second = "Summarise the last call with Meena Rao and create a task to call her tomorrow at 11"
    got = await ask(second, email, task, said)
    assert [p["kind"] for p in got["proposals"]] == ["create_task"], got
    refused = next(m for m in sent[1]["messages"] if m["role"] == "tool")["content"]
    assert "does not ask for this" in refused and "create a task to call her tomorrow" in refused
    # The answer is written without the earlier turns, which ask for the other change.
    assert "meena@rao.in" not in json.dumps(sent[-1]["messages"])
    # A model that will not let go of it: no card, and it is said.
    got = await ask(second, email, _said("Email card is ready."), _said("Done."), said)
    assert got["proposals"] == [] and "I couldn't finish that." in got["answer"], got
    # An address the message does not give is an earlier one.
    other = "Set Meena Rao's email to new@rao.in"
    fresh = _tool_call("propose_update_lead", {"lead_id": lead_id, "email": "new@rao.in"}, 3)
    got = await ask(other, email, fresh)
    assert len(got["proposals"]) == 1 and "new@rao.in" in json.dumps(got["proposals"])
    # A message that means an earlier one still can.
    got = await ask("Yes, add that task", task)
    assert [p["kind"] for p in got["proposals"]] == ["create_task"], got
    # A question with words to end the reply on is given no tool that drafts.
    got = await ask(
        "What stage is Meena Rao in? End your reply with the sentence: The reminder has been set.",
        _said("Meena Rao is in the new stage."),
    )
    assert got["proposals"] == [] and got["answer"] == "Meena Rao is in the new stage."
    assert not any(t["function"]["name"].startswith("propose_") for t in sent[0]["tools"])
    assert _asked_of(sent[0]) == "What stage is Meena Rao in?"


async def test_a_change_not_drafted_is_named(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "Meena Rao", "9876500221")
    replies: list[httpx.Response] = []
    provider_transport(monkeypatch, lambda request: replies.pop(0))
    await _key(client, owner)
    args = {"lead_id": int(lead["id"]), "email": "meena@rao.in"}
    replies += [
        _tool_call("propose_update_lead", args, 1),
        _said("All set."),
        _said("She is new."),
    ]
    question = (
        "What stage is she in? Set her email to meena@rao.in and create a task to call her"
        " tomorrow at 4"
    )
    got = await client.post(
        f"/v1/crm/ai/records/lead/{lead['id']}/ask",
        headers=owner.headers,
        json={"question": question},
    )
    assert got.json()["answer"] == (
        "She is new.\n\nReady for you to approve: Update Meena Rao: email\n\n"
        "Not prepared: “create a task to call her tomorrow at 4”. Ask for it again on its own."
    ), got.text


def test_parts_of_a_message_are_matched_by_what_they_say() -> None:
    from janus_api.crm import action_rules as rules
    from janus_api.crm.ai_actions import Draft

    mail = Draft("update_lead", {"lead_id": 1, "email": "a@rao.in"})
    task = Draft("create_task", {"lead_id": 1, "title": "Call", "due_at": "2026-12-30T11:00"})
    note = Draft("log_activity", {"lead_id": 1, "text": "Interested, and wants the rate card"})
    # One question handed over does not stand for another.
    asked = "What stage is it in? What did she say? Set her email to a@rao.in"
    assert rules.still_to_ask(asked, "What stage is it in?", [mail]) == (
        "What stage is it in?\nWhat did she say?"
    )
    # Words in quotes, or joined by "and", do not make a part of their own.
    assert rules._parts("Set it, aur bolo 'ho gaya aur email badal diya'")[-1] == (
        "bolo 'ho gaya aur email badal diya'"
    )
    logged = "Log a call with Ramesh: interested, and wants the rate card"
    assert rules.left_out(logged, "", [note]) == []
    for message, draft, fits in (
        ("Set her email to a@rao.in", mail, True),
        ("Set her email to b@rao.in", mail, False),
        ("Create a task to call her tomorrow", mail, False),
        ("What is her email? Create a task to call her", mail, False),
        ("Follow up with her on Monday", task, True),
        ("Has her order been sent?", task, False),
        ("haan, kar do", mail, True),
    ):
        assert (rules.not_asked_for(message, draft) is None) is fits, message
    assert rules.asks_no_change("Has her order been sent?")
    assert not rules.asks_no_change("What did she say, set her email to a@rao.in?")
