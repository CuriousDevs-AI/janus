"""Janus Intelligence proposes CRM changes; nothing changes until the asker approves, and then only
as they could change it by hand (crm/ai_actions, crm/action_rules, crm/ai_agent)."""

import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.crm.action_rules import day_of
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_ai import provider_transport

IST = ZoneInfo("Asia/Kolkata")
H = dict[str, str]


async def _lead(client: httpx.AsyncClient, who: H, name: str, phone: str, key: str) -> str:
    made = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": key},
        json={"name": name, "phone": phone, "requirement": "Office chairs"},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _ask(client: httpx.AsyncClient, who: H, question: str) -> dict[str, Any]:
    asked = await client.post(
        "/v1/crm/analytics/assistant", headers=who, json={"question": question}
    )
    assert asked.status_code == 200, asked.text
    return dict(asked.json())


async def _one(client: httpx.AsyncClient, who: H, question: str, kind: str) -> dict[str, Any]:
    found = await _ask(client, who, question)
    assert [p["kind"] for p in found["proposals"]] == [kind], (question, found)
    assert "approve" in found["answer"].lower()
    proposal = found["proposals"][0]
    assert proposal["status"] == "proposed" and proposal["source"] == "rules"
    return dict(proposal)


async def _approve(
    client: httpx.AsyncClient, who: H, action_id: str, edits: dict[str, Any] | None = None
) -> dict[str, Any]:
    done = await client.post(
        f"/v1/ai/actions/{action_id}/approve",
        headers=who,
        json={"payload": edits} if edits else None,
    )
    assert done.status_code == 200, done.text
    return dict(done.json())


async def _rows(admin: AsyncEngine, sql: str, **params: Any) -> list[Any]:
    async with admin.connect() as db:
        return list((await db.execute(text(sql), params)).all())


async def _name(admin: AsyncEngine, email: str, name: str) -> int:
    async with admin.begin() as db:
        return int(
            await db.scalar(
                text("UPDATE users SET name = :n WHERE email = :e RETURNING id"),
                {"n": name, "e": email},
            )
        )


def _tomorrow(hour: int, minute: int = 0) -> datetime:
    day = datetime.now(IST).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


async def _world(
    client: httpx.AsyncClient, mailbox: Mailbox, admin: AsyncEngine
) -> tuple[Any, H, int, H, int]:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    priya = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    rep_id = await _name(admin, "rep@example.com", "Rahul Verma")
    priya_id = await _name(admin, "priya@example.com", "Priya Singh")
    return owner, rep, rep_id, priya, priya_id


async def test_tasks_are_proposed_in_english_and_hinglish_and_made_only_on_approval(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    _owner, rep, rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334", "l1")

    task = await _one(client, rep, "Create a task to call Sharma tomorrow at 11", "create_task")
    assert task["summary"].startswith("Call task for Ramesh Sharma")
    assert {"label": "For", "value": f"Ramesh Sharma (lead #{lead})"} in task["fields"]
    when = next(e for e in task["editable"] if e["name"] == "due_at")
    assert when["type"] == "datetime" and datetime.fromisoformat(when["value"]) == _tomorrow(11)
    # Nothing is made before approval.
    assert (
        await _rows(admin_engine, "SELECT id FROM crm_activities WHERE source IN ('ai', 'manual')")
        == []
    )

    done = await _approve(client, rep, task["id"])
    assert done["status"] == "done" and done["result"]["recordKind"] == "task"
    assert done["result"]["href"] == "/activities" and done["editable"] == []
    rows = await _rows(
        admin_engine,
        "SELECT kind, lead_id, assigned_to, due_at, source, subject, completed_at"
        " FROM crm_activities WHERE id = :i",
        i=int(done["result"]["recordId"]),
    )
    kind, lead_id, assigned, due, source, subject, completed = rows[0]
    # The rules planner drafted it and the rep approved it: their own work, not the model's.
    assert (kind, lead_id, assigned, source) == ("call", int(lead), rep_id, "manual")
    assert due == _tomorrow(11) and completed is None and subject == "Call Ramesh Sharma"
    audit = await _rows(
        admin_engine, "SELECT details FROM audit_log WHERE action = 'ai.action_approved'"
    )
    assert audit and audit[0][0]["kind"] == "create_task"

    # Approving again changes nothing more.
    again = await _approve(client, rep, task["id"])
    assert again["result"] == done["result"]
    assert (
        len(
            await _rows(
                admin_engine, "SELECT id FROM crm_activities WHERE source IN ('ai', 'manual')"
            )
        )
        == 1
    )

    hinglish = await _one(
        client, rep, "Sharma ko kal shaam 5 baje call karna hai, task bana do", "create_task"
    )
    edit = next(e for e in hinglish["editable"] if e["name"] == "due_at")
    assert datetime.fromisoformat(edit["value"]) == _tomorrow(17)
    # Edited on the card before approving: the new time is checked and kept.
    done = await _approve(
        client, rep, hinglish["id"], {"due_at": _tomorrow(17, 30).isoformat(), "kind": "meeting"}
    )
    assert done["status"] == "done", done
    assert done["summary"].startswith("Meeting task")
    due = await _rows(
        admin_engine,
        "SELECT due_at, kind FROM crm_activities WHERE id = :i",
        i=int(done["result"]["recordId"]),
    )
    assert due[0] == (_tomorrow(17, 30), "meeting")

    # An edit that is not valid for the kind is refused, and an unknown field too.
    third = await _one(client, rep, "kal 11 baje Sharma ko call karna hai", "create_task")
    bad = await client.post(
        f"/v1/ai/actions/{third['id']}/approve", headers=rep, json={"payload": {"due_at": "x"}}
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_action"
    bad = await client.post(
        f"/v1/ai/actions/{third['id']}/approve", headers=rep, json={"payload": {"stage": "won"}}
    )
    assert bad.status_code == 422


async def test_a_follow_up_task_ask_is_a_task_not_the_follow_up_list(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    _owner, rep, rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    await _lead(client, rep, "Asha Patel", "9811100001", "a1")
    found = await _ask(client, rep, "add a follow-up task tomorrow 11am")
    assert found["intent"] == "create_task" and found["items"] == []
    task = found["proposals"][0]
    assert task["kind"] == "create_task" and "For" not in [f["label"] for f in task["fields"]]
    done = await _approve(client, rep, task["id"])
    rows = await _rows(
        admin_engine,
        "SELECT kind, lead_id, subject, due_at FROM crm_activities WHERE id = :i",
        i=int(done["result"]["recordId"]),
    )
    assert rows[0] == ("task", None, "Follow up", _tomorrow(11))

    # "My newest lead", as the welcome screen suggests.
    newest = await _lead(client, rep, "Nikhil Rao", "9811100002", "a2")
    task = await _one(
        client, rep, "Add a call task for my newest lead tomorrow 11am", "create_task"
    )
    assert any(f["value"] == f"Nikhil Rao (lead #{newest})" for f in task["fields"])

    # Questions are still answered as before.
    asked = await _ask(client, rep, "What follow-ups are due today?")
    assert asked["intent"] == "followups" and asked["proposals"] == []

    # Something Janus cannot do is said plainly, with nothing proposed.
    cant = await _ask(client, rep, "Send a WhatsApp to Asha")
    assert cant["proposals"] == [] and cant["answer"].startswith("I can't do that yet")


async def test_calls_are_logged_in_english_and_hinglish(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    _owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334", "l1")
    for ask, outcome in (
        ("Log a call with Ramesh: interested, send quote", "interested"),
        ("Ramesh Sharma se baat hui: phone nahi uthaya", "no_answer"),
    ):
        logged = await _one(client, rep, ask, "log_activity")
        assert (
            await _rows(
                admin_engine,
                "SELECT id FROM crm_activities WHERE source IN ('ai', 'manual') AND outcome = :o",
                o=outcome,
            )
            == []
        )
        done = await _approve(client, rep, logged["id"])
        assert done["result"]["recordKind"] == "activity"
        assert done["result"]["href"] == f"/leads/{lead}"
        rows = await _rows(
            admin_engine,
            "SELECT kind, outcome, source, completed_at IS NOT NULL, lead_id, description"
            " FROM crm_activities WHERE id = :i",
            i=int(done["result"]["recordId"]),
        )
        assert rows[0][:5] == ("call", outcome, "manual", True, int(lead))
    assert rows[0][5] == "phone nahi uthaya"


async def test_leads_are_added_in_english_and_hinglish_once(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    _owner, rep, rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _one(
        client,
        rep,
        "Add a lead Anil Mehta, 98111 22334, needs 50 chairs, from IndiaMart",
        "create_lead",
    )
    assert {"label": "Mobile", "value": "+919811122334"} in lead["fields"]
    assert await _rows(admin_engine, "SELECT id FROM leads") == []
    done = await _approve(client, rep, lead["id"])
    again = await _approve(client, rep, lead["id"])
    assert again["result"] == done["result"] and done["result"]["recordKind"] == "lead"
    rows = await _rows(
        admin_engine,
        "SELECT l.owner_id, l.source, l.source_label, l.requirement, c.name FROM leads l"
        " JOIN contacts c ON c.id = l.contact_id",
    )
    assert rows == [(rep_id, "indiamart", "Janus Intelligence", "50 chairs", "Anil Mehta")]

    hinglish = await _one(
        client, rep, "naya lead daalo: Sunil Verma 9822233344, 50 kursi chahiye", "create_lead"
    )
    done = await _approve(client, rep, hinglish["id"])
    assert done["status"] == "done"
    names = await _rows(admin_engine, "SELECT name FROM contacts ORDER BY id")
    assert [n for (n,) in names] == ["Anil Mehta", "Sunil Verma"]

    # No way to reach them: nothing is proposed, and it says what is missing.
    missing = await _ask(client, rep, "Add a lead Kiran Rao")
    assert missing["proposals"] == [] and "mobile number or an email" in missing["answer"]


async def test_deals_and_leads_move_stage_with_their_side_effects(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    gupta = await _lead(client, rep, "Gupta Traders", "9811133344", "g1")
    deal = await client.post(
        f"/v1/leads/{gupta}/deal", headers=rep, json={"name": "Gupta order", "amount": "90000"}
    )
    assert deal.status_code == 200, deal.text
    deal_id = deal.json()["id"]
    small = await _lead(client, rep, "Mohan Das", "9811133355", "m1")
    await client.post(
        f"/v1/leads/{small}/deal", headers=rep, json={"name": "Das order", "amount": "1000"}
    )

    moved = await _one(client, rep, "move the Gupta deal to negotiation", "move_deal_stage")
    stage = next(e for e in moved["editable"] if e["name"] == "stage")
    assert stage["type"] == "stage" and "negotiation" in [o["value"] for o in stage["options"]]
    assert (await _rows(admin_engine, "SELECT stage FROM deals WHERE id = :i", i=int(deal_id)))[0][
        0
    ] == "new"
    done = await _approve(client, rep, moved["id"])
    assert done["result"] == {
        "recordKind": "deal",
        "recordId": deal_id,
        "href": f"/deals/{deal_id}",
        "label": "Gupta order",
    }
    hinglish = await _one(client, rep, "Gupta deal ko proposal mein daal do", "move_deal_stage")
    await _approve(client, rep, hinglish["id"])
    biggest = await _one(client, rep, "Move my biggest open deal to Negotiation", "move_deal_stage")
    assert any(f["value"].startswith("Gupta order") for f in biggest["fields"])
    await _approve(client, rep, biggest["id"])
    assert (await _rows(admin_engine, "SELECT stage FROM deals WHERE id = :i", i=int(deal_id)))[0][
        0
    ] == "negotiation"

    # Lost needs a reason: Janus asks, and the chosen answer prepares it.
    asks = await _ask(client, rep, "mark the Gupta deal lost")
    assert asks["proposals"] == [] and asks["needs"]["question"].startswith("Why was")
    choice = next(c for c in asks["needs"]["choices"] if c["label"] == "Price too high")
    lost = await _one(client, rep, choice["value"], "move_deal_stage")
    await _approve(client, rep, lost["id"])
    # The same side effects as moving it by hand: closed, its history and audit written.
    rows = await _rows(
        admin_engine,
        "SELECT stage, lost_category, closed_at IS NOT NULL FROM deals WHERE id = :i",
        i=int(deal_id),
    )
    assert rows[0] == ("lost", "price", True)
    history = await _rows(
        admin_engine,
        "SELECT count(*) FROM audit_log WHERE action = 'deal.lost'",
    )
    assert history[0][0] == 1

    # A lead's stage, in English and Hinglish.
    asha = await _lead(client, rep, "Asha Patel", "9811100001", "a1")
    for ask, stage_key in (
        ("Mark the Asha lead as qualified", "qualified"),
        ("Asha ka lead contacted kar do", "contacted"),
    ):
        moved = await _one(client, rep, ask, "move_lead_stage")
        await _approve(client, rep, moved["id"])
        rows = await _rows(admin_engine, "SELECT stage FROM leads WHERE id = :i", i=int(asha))
        assert rows[0][0] == stage_key
    assert owner is not None


async def test_leads_are_handed_over_and_updated(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, _rep_id, _priya, priya_id = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334", "l1")

    # A rep cannot hand leads out, so nothing is proposed.
    refused = await _ask(client, rep, "Assign the Sharma lead to Priya")
    assert refused["proposals"] == [] and "managers" in refused["answer"]

    for ask in ("Assign the Sharma lead to Priya", "Sharma wala lead Priya ko de do"):
        given = await _one(client, owner.headers, ask, "assign_lead")
        person = given["editable"][0]
        assert person["type"] == "person" and person["value"] == priya_id
        assert priya_id in [o["value"] for o in person["options"]]
        await _approve(client, owner.headers, given["id"])
    rows = await _rows(admin_engine, "SELECT owner_id FROM leads WHERE id = :i", i=int(lead))
    assert rows[0][0] == priya_id
    told = await _rows(
        admin_engine, "SELECT id FROM notification_events WHERE user_id = :u", u=priya_id
    )
    assert told, "the new owner is told"

    changed = await _one(
        client, owner.headers, "Update Ramesh's requirement to 50 office chairs", "update_lead"
    )
    await _approve(client, owner.headers, changed["id"])
    follow = await _one(
        client, owner.headers, "Ramesh ka next follow-up parso set kar do", "update_lead"
    )
    await _approve(client, owner.headers, follow["id"])
    rows = await _rows(
        admin_engine,
        "SELECT requirement, next_follow_up_on FROM leads WHERE id = :i",
        i=int(lead),
    )
    assert rows[0] == ("50 office chairs", datetime.now(IST).date() + timedelta(days=2))


async def test_reject_expiry_and_privacy(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, _rep_id, priya, _ = await _world(client, mailbox, admin_engine)
    await _lead(client, rep, "Ramesh Sharma", "9811122334", "l1")
    kavita = await _lead(client, priya, "Kavita Joshi", "9811155566", "k1")

    first = await _one(client, rep, "Create a task to call Sharma tomorrow at 11", "create_task")
    rejected = await client.post(f"/v1/ai/actions/{first['id']}/reject", headers=rep)
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    late = await client.post(f"/v1/ai/actions/{first['id']}/approve", headers=rep)
    assert late.status_code == 409 and late.json()["error"]["code"] == "action_rejected"

    second = await _one(client, rep, "Create a task to call Sharma tomorrow at 11", "create_task")
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE ai_actions SET expires_at = now() - interval '1 minute' WHERE id = :i"),
            {"i": int(second["id"])},
        )
    lapsed = await client.post(f"/v1/ai/actions/{second['id']}/approve", headers=rep)
    assert lapsed.status_code == 409 and lapsed.json()["error"]["code"] == "action_expired"
    listed = (await client.get(f"/v1/ai/actions?ids={second['id']}", headers=rep)).json()
    assert [a["status"] for a in listed] == ["expired"]
    assert (
        await _rows(admin_engine, "SELECT id FROM crm_activities WHERE source IN ('ai', 'manual')")
        == []
    )

    # Another rep's lead is out of reach: not found, so nothing is proposed.
    other = await _ask(client, rep, "Create a task to call Kavita tomorrow at 11")
    # Said plainly: it is someone else's, never another record of the asker's in its place.
    assert other["proposals"] == [] and other["answer"].startswith("That lead isn't yours")
    edited = await _one(client, rep, "Create a task to call Sharma tomorrow at 11", "create_task")
    # Pointing the card at her lead is refused too.
    sneaky = await client.post(
        f"/v1/ai/actions/{edited['id']}/approve",
        headers=rep,
        json={"payload": {"lead_id": int(kavita)}},
    )
    assert sneaky.status_code == 404, sneaky.text

    # Nobody else can see, approve or cancel someone's proposal, not even the owner.
    for who in (priya, owner.headers):
        assert (await client.get("/v1/ai/actions", headers=who)).json() == []
        stolen = await client.post(f"/v1/ai/actions/{edited['id']}/approve", headers=who)
        assert stolen.status_code == 404
        assert (
            await client.post(f"/v1/ai/actions/{edited['id']}/reject", headers=who)
        ).status_code == 404
    mine = (await client.get("/v1/ai/actions?status=proposed", headers=rep)).json()
    assert [a["id"] for a in mine] == [edited["id"]]

    # Checked again when approved: a lead handed to someone else since is refused then.
    lead_id = (
        next(f["value"] for f in edited["fields"] if f["label"] == "For").split("#")[1].rstrip(")")
    )
    handed = await client.post(
        "/v1/leads/assign",
        headers=owner.headers,
        json={
            "leadIds": [lead_id],
            "ownerId": str(await _name(admin_engine, "priya@example.com", "Priya Singh")),
        },
    )
    assert handed.status_code == 200, handed.text
    failed = await _approve(client, rep, edited["id"])
    assert failed["status"] == "failed" and failed["error"] == "Lead not found."
    assert (
        await _rows(admin_engine, "SELECT id FROM crm_activities WHERE source IN ('ai', 'manual')")
        == []
    )

    # The chat keeps the cards, so they redraw after a reload.
    chat = (await client.get("/v1/ai/chats/crm-sales", headers=rep)).json()
    saved = [t for t in chat if t["meta"].get("proposals")]
    assert saved and saved[-1]["meta"]["proposals"][0]["id"] == edited["id"]


async def test_a_name_that_fits_two_records_is_asked_about(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    _owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    ramesh = await _lead(client, rep, "Ramesh Sharma", "9811122334", "r1")
    sunita = await _lead(client, rep, "Sunita Sharma", "9811122335", "s1")
    asked = await _ask(client, rep, "Create a task to call Sharma tomorrow at 11")
    assert asked["proposals"] == []
    labels = [c["label"] for c in asked["needs"]["choices"]]
    assert sorted(labels) == sorted(
        [f"Ramesh Sharma (lead #{ramesh})", f"Sunita Sharma (lead #{sunita})"]
    )
    pick = next(c for c in asked["needs"]["choices"] if c["label"].startswith("Sunita"))
    task = await _one(client, rep, pick["value"], "create_task")
    assert {"label": "For", "value": f"Sunita Sharma (lead #{sunita})"} in task["fields"]
    chat = (await client.get("/v1/ai/chats/crm-sales", headers=rep)).json()
    assert chat[0]["meta"]["needs"]["question"] == "Which Sharma?"


def _tool_call(name: str, arguments: dict[str, Any], n: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": f"call-{n}",
            "object": "chat.completion",
            "created": 1,
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": f"tool-{n}",
                                "type": "function",
                                "function": {"name": name, "arguments": json.dumps(arguments)},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        },
    )


def _said(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "call-final",
            "object": "chat.completion",
            "created": 1,
            "model": "gpt-4o-mini",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100},
        },
    )


async def test_the_model_uses_tools_and_only_proposes(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334", "l1")
    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    saved = await client.put(
        "/v1/ai/credentials/openai",
        headers=owner.headers,
        json={"model": "gpt-4o-mini", "apiKey": "provider-key-1234"},
    )
    assert saved.status_code == 200, saved.text

    due = _tomorrow(11).strftime("%Y-%m-%dT%H:%M")
    replies += [
        _tool_call("search_records", {"query": "Sharma"}, 1),
        _tool_call(
            "propose_create_task",
            {"lead_id": int(lead), "title": "Call Ramesh Sharma", "due_at": due, "kind": "call"},
            2,
        ),
    ]
    found = await _ask(client, rep, "Sharma ko kal 11 baje call karna hai")
    assert found["mode"] == "ai", found
    assert [p["kind"] for p in found["proposals"]] == ["create_task"]
    assert found["proposals"][0]["source"] == "ai"
    assert "approve" in found["answer"].lower()
    assert [i["href"] for i in found["items"]] == [f"/leads/{lead}"]
    assert len(sent) == 2 and not replies  # Drafted: no further call whose text is not shown.
    names = {t["function"]["name"] for t in sent[0]["tools"]}
    assert {"search_records", "get_record", "crm_figures", "propose_create_task"} <= names
    tool_result = next(m for m in sent[1]["messages"] if m["role"] == "tool")
    assert json.loads(tool_result["content"])["data"][0]["id"] == int(lead)
    assert await _rows(admin_engine, "SELECT id FROM crm_activities WHERE source = 'ai'") == []
    done = await _approve(client, rep, found["proposals"][0]["id"])
    rows = await _rows(
        admin_engine,
        "SELECT due_at, source FROM crm_activities WHERE id = :i",
        i=int(done["result"]["recordId"]),
    )
    assert rows[0] == (_tomorrow(11), "ai")
    usage = await _rows(
        admin_engine,
        "SELECT count(*) FROM ai_usage WHERE feature = 'crm_assistant' AND status = 'succeeded'",
    )
    assert usage[0][0] == 2

    # A question that asks for no change is not offered the write tools, so words inside a
    # record cannot start one.
    replies += [_said("You have one open lead, [Ramesh Sharma](/leads/1).")]
    plain = await _ask(client, rep, "Tell me about Sharma")
    assert plain["proposals"] == []
    assert not any(t["function"]["name"].startswith("propose_") for t in sent[-1]["tools"])

    # The model refusing a lead out of reach gets an error back, not a proposal.
    priya_lead = await _lead(client, _priya, "Kavita Joshi", "9811155566", "k1")
    replies += [
        _tool_call(
            "propose_create_task",
            {"lead_id": int(priya_lead), "title": "Call", "due_at": due, "kind": "call"},
            3,
        ),
        _said("I could not prepare that."),
    ]
    out_of_reach = await _ask(client, rep, "Create a task to call Kavita tomorrow at 11")
    assert out_of_reach["proposals"] == []
    tool_result = [m for m in sent[-1]["messages"] if m["role"] == "tool"][-1]
    assert "not in your CRM" in tool_result["content"]


async def test_a_model_failure_falls_back_to_the_rules(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    await _lead(client, rep, "Ramesh Sharma", "9811122334", "l1")

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions") and b"tools" not in request.content:
            return _said("OK")
        return httpx.Response(503, json={"error": {"message": "overloaded, try again later"}})

    provider_transport(monkeypatch, respond)
    saved = await client.put(
        "/v1/ai/credentials/openai",
        headers=owner.headers,
        json={"model": "gpt-4o-mini", "apiKey": "provider-key-1234"},
    )
    assert saved.status_code == 200, saved.text
    found = await _ask(client, rep, "Create a task to call Sharma tomorrow at 11")
    assert found["mode"] == "rules"
    assert [(p["kind"], p["source"]) for p in found["proposals"]] == [("create_task", "rules")]
    failed = await _rows(
        admin_engine, "SELECT status, error_code FROM ai_usage WHERE feature = 'crm_assistant'"
    )
    assert failed == [("failed", "ai_busy")]


async def test_a_question_beside_a_change_does_not_decide_the_change(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    """Without the model: "when was that lead created?" was read as "create a lead"."""
    _owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Meena Rao", "9811122334", "l1")
    move = "Also move that lead to contacted."
    left = "I haven't answered your question: ask it again on its own."
    for asked in (
        f"What does Meena Rao want and when was that lead created? {move}",
        f"When was the Meena Rao lead created and what stage is it in? {move}",
    ):
        found = await _ask(client, rep, asked)
        assert [p["kind"] for p in found["proposals"]] == ["move_lead_stage"], found
        assert {"label": "To", "value": "Contacted"} in found["proposals"][0]["fields"]
        assert found["answer"] == f"I've prepared this — approve to save it. {left}"
    # Nobody named: which lead is asked, not the words of the question looked up as a name.
    nobody = await _ask(client, rep, f"When was that lead created? {move}")
    assert nobody["proposals"] == [] and nobody["answer"].startswith("Tell me which lead"), nobody
    on_record = await client.post(
        f"/v1/crm/ai/records/lead/{lead}/ask",
        headers=rep,
        json={"question": f"When was this lead created and what stage is it in? {move}"},
    )
    assert [p["kind"] for p in on_record.json()["proposals"]] == ["move_lead_stage"]
    # A change on its own reads as before, "lead add karo" included.
    added = await _ask(client, rep, "Ek lead add karo: Suresh Kumar 9811122335")
    assert [p["kind"] for p in added["proposals"]] == ["create_lead"], added
    assert left not in added["answer"]
    # What the lead is for is the requirement, not part of the name; a colleague is neither.
    for asked, name, wants in (
        ("Add a lead Sunita Rao 9811122336 for silk", "Sunita Rao", "silk"),
        (
            "Add a lead Sunita Rao for silk sarees from IndiaMart, 9811122336",
            "Sunita Rao",
            "silk sarees",
        ),
        ("Add a lead for Sunita Rao, 9811122336", "Sunita Rao", None),
        ("Add a lead Sunita Rao 9811122336 for me", "Sunita Rao", None),
    ):
        (card,) = (await _ask(client, rep, asked))["proposals"]
        shown = {f["label"]: f["value"] for f in card["fields"]}
        assert shown["Name"] == name and shown.get("Requirement") == wants, (asked, shown)


async def test_each_change_in_one_message_gets_its_own_card_without_a_model(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    """Without a model, a message with two changes made one card: of the last kind, with the
    other's words mixed into it, and nothing said about what was dropped."""
    owner = await signup(client, mailbox)
    lead_ids = {}
    for name, phone in (("Sunil Shah", "9866612345"), ("Anil Gupta", "9866512345")):
        lead_ids[name] = int(await _lead(client, owner.headers, name, phone, name))
    deal = await client.post(
        f"/v1/leads/{lead_ids['Anil Gupta']}/deal",
        headers=owner.headers,
        json={"name": "Wool order", "amount": "50000", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    friday = day_of("friday", datetime.now(IST).date())

    async def ask(question: str, lead: str = "") -> dict[str, Any]:
        url = "/v1/crm/analytics/assistant"
        if lead:
            url = f"/v1/crm/ai/records/lead/{lead_ids[lead]}/ask"
        got = await client.post(url, headers=owner.headers, json={"question": question})
        assert got.status_code == 200 and got.json()["mode"] == "rules", got.text
        return got.json()  # type: ignore[no-any-return]

    def cards(got: dict[str, Any]) -> list[str]:
        return [p["summary"] for p in got["proposals"]]

    def fields(got: dict[str, Any], i: int) -> dict[str, str]:
        return {f["label"]: f["value"] for f in got["proposals"][i]["fields"]}

    both = "I've prepared these — approve each one to save it."
    one = "I've prepared this — approve to save it."
    move = "Move the Gupta deal to Negotiation"
    got = await ask(f"{move} and create a task to call Sunil Shah tomorrow 11am")
    assert [p["kind"] for p in got["proposals"]] == ["move_deal_stage", "create_task"], got
    assert got["answer"] == both and "Sunil Shah" in str(got["proposals"][1])
    assert "Sunil" not in str(got["proposals"][0]) and "Gupta" not in str(got["proposals"][1])
    # Each task keeps its own day and kind; "her" is the record on screen, or the one named.
    tasks = "to call her tomorrow and a task to email her on Friday"
    for question, lead in (
        (f"A task {tasks}", "Sunil Shah"),
        (f"Create a task {tasks}", "Sunil Shah"),
        ("Create a task to call Sunil Shah tomorrow and email her on Friday", ""),
    ):
        got = await ask(question, lead)
        assert got["answer"] == both, (question, got)
        due = [
            datetime.fromisoformat(e["value"]).astimezone(IST).date()
            for p in got["proposals"]
            for e in p["editable"]
            if e["type"] == "datetime"
        ]
        assert due == [_tomorrow(11).date(), friday], (question, due)
        assert ["Call Sunil Shah" in str(p) for p in got["proposals"]] == [True, False]
        assert ["Email Sunil Shah" in str(p) for p in got["proposals"]] == [False, True]
    got = await ask("Move Sunil Shah to contacted and remind me to call him on Friday")
    assert [p["kind"] for p in got["proposals"]] == ["move_lead_stage", "create_task"]
    assert "Call Sunil Shah" in str(got["proposals"][1])
    got = await ask(
        "Move it to contacted, set her company to Shah Mills and log a note: likes blue",
        "Sunil Shah",
    )
    assert [p["kind"] for p in got["proposals"]] == [
        "move_lead_stage",
        "update_lead",
        "log_activity",
    ], got
    assert fields(got, 1)["Company"] == "Shah Mills" and "likes blue" in str(fields(got, 2))
    assert "blue (lead" not in str(got["proposals"][2])  # The page's own mark is not in the note.
    # Two values for one lead are one card, each value its own.
    got = await ask("Set her company to Shah Mills and email to s@shah.in", "Sunil Shah")
    assert len(got["proposals"]) == 1 and got["answer"] == one, got
    assert fields(got, 0)["Company"] == "Shah Mills" and fields(got, 0)["Email"] == "s@shah.in"

    got = await ask("Set her requirement to denim 200 m. Reply only with done.", "Sunil Shah")
    assert fields(got, 0)["Requirement"] == "denim 200 m" and got["answer"] == one, got

    # What cannot be drafted is named with the reason, beside the card for the rest.
    got = await ask(f"{move} and delete the lead Sunil Shah")
    assert [p["kind"] for p in got["proposals"]] == ["move_deal_stage"]
    assert got["answer"].startswith(
        f"{one} Not prepared: “delete the lead Sunil Shah”. I can't do that yet."
    ), got["answer"]
    got = await ask("Create a task to call Sunil Shah tomorrow and move Nobody Here to contacted")
    assert [p["kind"] for p in got["proposals"]] == ["create_task"]
    assert "Not prepared: “move Nobody Here to contacted”. I couldn't find" in got["answer"]
    got = await ask("Move the Gupta deal to lost and create a task to call Sunil Shah tomorrow")
    assert [p["kind"] for p in got["proposals"]] == ["create_task"]
    assert "Not prepared: “Move the Gupta deal to lost”. Why was" in got["answer"]
    assert got["needs"]["question"].startswith("Why was")
    got = await ask("Add a lead Ravi Kumar, 98765 00017 and remind me to call him tomorrow")
    assert [p["kind"] for p in got["proposals"]] == ["create_lead"], got
    assert "“remind me to call him tomorrow”. Ask for it again once" in got["answer"]
    assert "remind" not in str(got["proposals"])

    # One change stays one card, with all its words; a question beside two is still said.
    got = await ask("Log a call with Sunil Shah: interested, wants 200 m and send the quote")
    assert len(got["proposals"]) == 1 and got["answer"] == one, got
    assert "wants 200 m and send the quote" in str(got["proposals"][0])
    got = await ask(f"What stage is Sunil Shah in? {move} and remind me to call Sunil Shah Friday")
    assert len(got["proposals"]) == 2 and got["answer"] == (
        f"{both} I haven't answered your question: ask it again on its own."
    ), got
