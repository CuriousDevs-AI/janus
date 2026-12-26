"""AI on every record (crm/ai_record): a brief, drafts and questions on a lead, deal or customer.

Without a key everything comes from Janus rules and says so; with one, the model writes the brief
(kept until the record changes) and the drafts, and answers questions with the record pinned.
Nothing changes a record or sends a message: a task or a logged message is a proposal. A record the
person may not see is a 404 on every route, and a provider failure is the rules answer with the
reason, never a 500. The provider is mocked at HTTP level.
"""

import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.test_ai import provider_transport
from tests.test_ai_actions import _approve, _rows, _said, _tool_call, _world

IST = ZoneInfo("Asia/Kolkata")
H = dict[str, str]
BASE = "/v1/crm/ai/records"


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
        json={"name": name, "phone": phone, "requirement": "Cotton poplin, 2000 metres"},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def _note(client: httpx.AsyncClient, who: H, lead_id: str, body: str) -> None:
    made = await client.post(f"/v1/leads/{lead_id}/notes", headers=who, json={"body": body})
    assert made.status_code == 201, made.text


async def _activities(admin: AsyncEngine) -> int:
    return len(await _rows(admin, "SELECT id FROM crm_activities WHERE kind <> 'note'"))


def _tomorrow_11() -> str:
    day = datetime.now(IST).date() + timedelta(days=1)
    return f"{day.isoformat()}T11:00"


async def test_rules_brief_without_a_key_and_its_next_step_is_only_a_proposal(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    _owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334")

    got = await client.get(f"{BASE}/lead/{lead['id']}/brief", headers=rep)
    assert got.status_code == 200, got.text
    brief = got.json()
    assert brief["mode"] == "rules" and brief["aiAvailable"] is False
    assert "No AI was used" in brief["notice"]
    assert brief["summary"][0]["text"].startswith("Ramesh Sharma")
    assert any("Cotton poplin" in line["text"] for line in brief["summary"])
    assert "no_next_step" in {r["code"] for r in brief["risks"]}
    step = brief["nextStep"]
    assert step["taskKind"] == "call" and "qualify" in step["text"]
    assert brief["canPropose"] is True and brief["open"] is True
    # Asking for the AI brief without a key writes nothing and still answers with rules.
    wrote = await client.post(f"{BASE}/lead/{lead['id']}/brief", headers=rep)
    assert wrote.status_code == 200 and wrote.json()["mode"] == "rules"

    before = await _activities(admin_engine)
    proposed = await client.post(
        f"{BASE}/lead/{lead['id']}/task",
        headers=rep,
        json={"kind": step["taskKind"], "title": step["taskTitle"], "dueAt": step["dueAt"]},
    )
    assert proposed.status_code == 200, proposed.text
    card = proposed.json()
    assert card["kind"] == "create_task" and card["status"] == "proposed"
    assert await _activities(admin_engine) == before
    done = await _approve(client, rep, card["id"])
    assert done["status"] == "done"
    assert await _activities(admin_engine) == before + 1
    # Pressing "Create this task" again finds the open task instead of making a second one; a
    # different time is a new task.
    task = {"kind": step["taskKind"], "title": step["taskTitle"], "dueAt": step["dueAt"]}
    twice = await client.post(f"{BASE}/lead/{lead['id']}/task", headers=rep, json=task)
    second = await _approve(client, rep, twice.json()["id"])
    assert second["status"] == "done" and "already on the list" in second["result"]["label"]
    assert second["result"]["recordId"] == done["result"]["recordId"]
    assert await _activities(admin_engine) == before + 1
    later = {
        **task,
        "dueAt": (datetime.fromisoformat(step["dueAt"]) + timedelta(hours=2)).isoformat(),
    }
    other = await client.post(f"{BASE}/lead/{lead['id']}/task", headers=rep, json=later)
    assert (await _approve(client, rep, other.json()["id"]))["status"] == "done"
    assert await _activities(admin_engine) == before + 2

    # The task is now the next step: no "no next step" flag, and no second task offered.
    again = (await client.get(f"{BASE}/lead/{lead['id']}/brief", headers=rep)).json()
    assert "no_next_step" not in {r["code"] for r in again["risks"]}
    assert again["nextStep"]["taskKind"] is None
    assert any(s["kind"] == "task" for s in again["sources"])

    # A sent message, logged only through a proposal.
    logged = await client.post(
        f"{BASE}/lead/{lead['id']}/log",
        headers=rep,
        json={"channel": "whatsapp", "text": "Sent the rate card"},
    )
    assert logged.status_code == 200 and logged.json()["kind"] == "log_activity"
    assert logged.json()["status"] == "proposed"


async def test_every_route_is_a_404_for_a_record_out_of_reach(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, _rep_id, priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334")
    customer = lead["customerId"]
    calls = [
        ("GET", f"{BASE}/lead/{lead['id']}/brief", None),
        ("POST", f"{BASE}/lead/{lead['id']}/brief", None),
        ("POST", f"{BASE}/lead/{lead['id']}/draft", {"channel": "whatsapp"}),
        ("POST", f"{BASE}/lead/{lead['id']}/ask", {"question": "what does he want?"}),
        (
            "POST",
            f"{BASE}/lead/{lead['id']}/task",
            {"title": "Call", "dueAt": "2030-01-01T11:00:00+05:30"},
        ),
        ("POST", f"{BASE}/lead/{lead['id']}/log", {"channel": "email", "text": "Sent"}),
        ("GET", f"{BASE}/customer/{customer}/brief", None),
        ("GET", f"{BASE}/lead/999999/brief", None),
    ]
    for method, url, body in calls:
        res = await client.request(method, url, headers=priya, json=body)
        assert res.status_code == 404, (url, res.status_code, res.text)
    assert (await client.get(f"{BASE}/lead/{lead['id']}/brief", headers=owner.headers)).is_success
    customer_brief = await client.get(f"{BASE}/customer/{customer}/brief", headers=rep)
    assert customer_brief.status_code == 200, customer_brief.text
    assert customer_brief.json()["summary"][0]["text"].startswith("Ramesh Sharma: 1 lead")
    assert (await client.get(f"{BASE}/contact/{customer}/brief", headers=rep)).status_code == 422
    assert await _rows(admin_engine, "SELECT id FROM ai_actions") == []


async def test_ai_brief_is_cited_kept_until_the_record_changes_and_counted(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334")
    await _note(client, rep, lead["id"], "Wants samples before ordering")
    note_id = (await _rows(admin_engine, "SELECT id FROM crm_activities WHERE kind = 'note'"))[0][0]
    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    await _key(client, owner)

    url = f"{BASE}/lead/{lead['id']}/brief"
    first = (await client.get(url, headers=rep)).json()
    assert first["mode"] == "rules" and first["aiAvailable"] is True and sent == []

    reply = {
        "summary": [
            "Ramesh Sharma wants 2000 metres of cotton poplin.",
            f"He asked for samples before ordering [N{note_id}][A999999].",
        ],
        "next_step": {
            "text": f"Send samples and call to confirm [N{note_id}].",
            "task_kind": "call",
            "task_title": "Call Ramesh about samples",
            "due": _tomorrow_11(),
        },
    }
    replies.append(_said("```json\n" + json.dumps(reply) + "\n```"))
    wrote = (await client.post(url, headers=rep)).json()
    assert wrote["mode"] == "ai" and wrote["cached"] is False and wrote["notice"] is None
    assert len(sent) == 1
    system = sent[0]["messages"][0]["content"]
    assert "Cotton poplin" in system and "Wants samples before ordering" in system
    assert "quoted data" in system
    assert wrote["summary"][1] == {
        "text": "He asked for samples before ordering.",
        "refs": [f"N{note_id}"],  # an unknown ref is dropped
    }
    step = wrote["nextStep"]
    assert step["taskTitle"] == "Call Ramesh about samples" and step["refs"] == [f"N{note_id}"]
    assert datetime.fromisoformat(step["dueAt"]).astimezone(IST).hour == 11
    # Risks stay rules: facts, never the model's opinion.
    assert "no_next_step" in {r["code"] for r in wrote["risks"]}

    # Kept: the next visit (anyone with the same facts) reads it without a model call.
    kept = (await client.get(url, headers=owner.headers)).json()
    assert kept["mode"] == "ai" and kept["cached"] is True and len(sent) == 1
    again = (await client.post(url, headers=rep)).json()
    assert again["cached"] is True and len(sent) == 1

    # The record changes: the kept brief no longer fits, and the rules brief shows until asked.
    await _note(client, rep, lead["id"], "Samples sent by courier")
    changed = (await client.get(url, headers=rep)).json()
    assert changed["mode"] == "rules" and len(sent) == 1
    replies.append(_said(json.dumps({"summary": ["Samples were sent."], "next_step": None})))
    fresh = (await client.post(url, headers=rep)).json()
    assert fresh["mode"] == "ai" and fresh["cached"] is False and len(sent) == 2
    # The model gave no next step: the rules one stays.
    assert fresh["nextStep"]["taskKind"] == "call"
    rows = await _rows(admin_engine, "SELECT count(*) FROM crm_record_briefs")
    assert rows == [(1,)]
    usage = await _rows(
        admin_engine, "SELECT feature, status FROM ai_usage WHERE feature = 'crm_record_brief'"
    )
    assert usage == [("crm_record_brief", "succeeded")] * 2


async def test_provider_errors_and_unreadable_answers_fall_back_to_rules(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334")
    replies: list[httpx.Response] = []
    provider_transport(monkeypatch, lambda request: replies.pop(0))
    await _key(client, owner)
    url = f"{BASE}/lead/{lead['id']}"

    replies.append(httpx.Response(429, json={"error": {"message": "Rate limit reached"}}))
    limited = await client.post(f"{url}/brief", headers=rep)
    assert limited.status_code == 200, limited.text
    assert limited.json()["mode"] == "rules" and limited.json()["fallback"] == "rate_limited"
    assert "rate limit" in limited.json()["notice"]
    assert limited.json()["summary"][0]["text"].startswith("Ramesh Sharma")

    replies.append(httpx.Response(500, json={"error": {"message": "boom"}}))
    failed = (await client.post(f"{url}/brief", headers=rep)).json()
    assert failed["mode"] == "rules" and failed["fallback"] == "provider_error"

    replies.append(_said("Ramesh is a good lead, call him."))
    unread = (await client.post(f"{url}/brief", headers=rep)).json()
    assert unread["mode"] == "rules" and unread["fallback"] == "unreadable"
    assert await _rows(admin_engine, "SELECT id FROM crm_record_briefs") == []

    replies.append(httpx.Response(429, json={"error": {"message": "Rate limit reached"}}))
    drafted = await client.post(f"{url}/draft", headers=rep, json={"channel": "whatsapp"})
    assert drafted.status_code == 200
    assert drafted.json()["mode"] == "rules" and drafted.json()["fallback"] == "rate_limited"
    assert drafted.json()["text"].startswith("Hi Ramesh")

    replies.append(httpx.Response(429, json={"error": {"message": "Rate limit reached"}}))
    asked = await client.post(
        f"{url}/ask", headers=rep, json={"question": "Create a task to call him tomorrow at 11"}
    )
    assert asked.status_code == 200, asked.text
    found = asked.json()
    assert found["mode"] == "rules" and found["fallback"] == "rate_limited"
    assert [(p["kind"], p["source"]) for p in found["proposals"]] == [("create_task", "rules")]


async def test_drafts_follow_the_language_and_never_leak_internal_notes(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334")
    url = f"{BASE}/lead/{lead['id']}/draft"

    english = (await client.post(url, headers=rep, json={"channel": "whatsapp"})).json()
    assert english["language"] == "en" and english["mode"] == "rules"
    assert english["text"].startswith("Hi Ramesh") and "Cotton poplin" in english["text"]
    assert english["subject"] is None
    assert "No WhatsApp consent is recorded for this customer." in english["warnings"]
    hinglish = (
        await client.post(url, headers=rep, json={"channel": "whatsapp", "language": "hinglish"})
    ).json()
    assert hinglish["language"] == "hinglish" and hinglish["text"].startswith("Namaste Ramesh ji")
    email = (await client.post(url, headers=rep, json={"channel": "email"})).json()
    assert email["subject"].startswith("Following up") and email["text"].startswith("Dear Ramesh")

    # The customer writes in Hinglish (the notes say so): auto picks it.
    await _note(client, rep, lead["id"], "Customer bola rate kal bhejo, kitna discount milega")
    auto = (await client.post(url, headers=rep, json={"channel": "whatsapp"})).json()
    assert auto["language"] == "hinglish"

    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    replies.append(
        _said("Subject: Aapka poplin order\n\nNamaste Ramesh ji,\nRate card bhej raha hoon.")
    )
    drafted = (
        await client.post(url, headers=rep, json={"channel": "email", "purpose": "send rate card"})
    ).json()
    assert drafted["mode"] == "ai" and drafted["language"] == "hinglish"
    assert drafted["subject"] == "Aapka poplin order"
    assert drafted["text"].startswith("Namaste Ramesh ji")
    system = sent[0]["messages"][0]["content"]
    assert "Roman Hinglish" in system and "never Devanagari" in system
    # Internal notes are not given to a message meant for the customer.
    assert "discount milega" not in system and "send rate card" in sent[0]["messages"][1]["content"]
    usage = await _rows(admin_engine, "SELECT feature FROM ai_usage WHERE status = 'succeeded'")
    assert ("crm_record_draft",) in usage
    # A draft is never sent: no message was queued anywhere.
    assert await _rows(admin_engine, "SELECT id FROM crm_activities WHERE kind <> 'note'") == []


async def test_asking_about_a_record_pins_it_and_only_proposes(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334")
    url = f"{BASE}/lead/{lead['id']}/ask"

    # Without a key: a request for a change is about this record; a question gets the honest list.
    rules = (
        await client.post(url, headers=rep, json={"question": "Remind me to call him kal 11 baje"})
    ).json()
    assert rules["mode"] == "rules"
    assert [p["kind"] for p in rules["proposals"]] == ["create_task"]
    assert {"label": "For", "value": f"Ramesh Sharma (lead #{lead['id']})"} in rules["proposals"][
        0
    ]["fields"]
    plain = (await client.post(url, headers=rep, json={"question": "what does he want?"})).json()
    assert plain["mode"] == "rules" and "Without an AI key" in plain["answer"]

    sent: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    before = await _activities(admin_engine)
    replies += [
        _tool_call(
            "propose_create_task",
            {"lead_id": int(lead["id"]), "due_at": _tomorrow_11(), "kind": "call"},
            1,
        ),
    ]
    asked = await client.post(
        url, headers=rep, json={"question": "Create a task to call him tomorrow at 11"}
    )
    assert asked.status_code == 200, asked.text
    found = asked.json()
    assert found["mode"] == "ai"
    assert found["answer"].startswith("Ready for you to approve: Call task for Ramesh Sharma")
    assert [(p["kind"], p["source"], p["status"]) for p in found["proposals"]] == [
        ("create_task", "ai", "proposed")
    ]
    system = sent[0]["messages"][0]["content"]
    assert f"The salesperson is looking at lead Ramesh Sharma (/leads/{lead['id']})" in system
    assert '"lead_id": ' + lead["id"] in system
    # Proposed, not made.
    assert await _activities(admin_engine) == before

    # A question about the record: answered from the pinned facts, no write tools offered.
    sent.clear()
    replies.append(_said("He wants 2000 metres of cotton poplin."))
    what = (await client.post(url, headers=rep, json={"question": "what does he want?"})).json()
    assert what["mode"] == "ai" and what["proposals"] == []
    names = {t["function"]["name"] for t in sent[0]["tools"]}
    assert not any(n.startswith("propose_") for n in names)


def test_record_facts_give_india_dates() -> None:
    """A lead made at 01:24 on 1 Dec India time was made on 1 Dec, though it is 30 Nov in UTC."""
    from datetime import UTC
    from decimal import Decimal

    from janus_api.crm.ai_record import Facts, facts_data
    from janus_api.crm.models import Contact, Deal, Lead

    made = datetime(2026, 11, 30, 19, 54, tzinfo=UTC)  # 1 Dec 01:24 IST
    lead = Lead(id=1, stage="new", source="manual", requirement="", created_at=made)
    deal = Deal(
        id=2, name="Cotton", stage="new", amount=Decimal("1000"), created_at=made, updated_at=made
    )
    facts = Facts(
        kind="deal",
        id=2,
        title="Cotton",
        href="/deals/2",
        contact=Contact(name="Kavya", company="", do_not_contact=False, whatsapp_opt_in=False),
        tz="Asia/Kolkata",
        now=datetime(2026, 12, 1, 9, 0, tzinfo=IST),
        owner="Priya",
        lead=lead,
        deal=deal,
    )
    data = facts_data(facts)
    assert data["lead"]["created"] == data["deal"]["created"] == "1 Dec 2026, 1:24 am"
    assert data["deal"]["updated"].startswith("2026-12-01T01:24")


async def test_when_a_record_was_created_is_said_on_the_company_clock(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Ramesh Sharma", "9811122334")
    # 00:30 in India is the evening before in UTC: the day said is India's.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE leads SET created_at = '2026-12-08 19:00+00' WHERE id = :i"),
            {"i": int(lead["id"])},
        )
    url = f"{BASE}/lead/{lead['id']}/ask"
    question = {"question": "When was this lead created, date and time?"}

    rules = (await client.post(url, headers=rep, json=question)).json()
    assert rules["mode"] == "rules"
    assert rules["answer"] == "This lead was created on 9 Dec 2026, 12:30 am."
    # Only a question about this record's creation gets its date; advice or another thing it
    # names gets the rules reply.
    for asked, about_it in (
        ("When did this lead come in?", True),
        ("Yeh lead kab aaya?", True),
        ("When should I create a deal for this?", False),
        ("When was the customer created?", False),
        ("When was the invoice created?", False),
        ("When was the task for this lead created?", False),
        ("When was Ramesh Sharma's lead created?", True),
        ("Please tell me when this lead was created", True),
        ("When was the website created?", False),
        ("When was the sample created?", False),
        ("When was the website for this lead created?", False),
    ):
        said = (await client.post(url, headers=rep, json={"question": asked})).json()
        assert said["mode"] == "rules", (asked, said)
        assert said["answer"].startswith("This lead was created on") is about_it, (asked, said)
        assert about_it or "Without an AI key" in said["answer"], (asked, said)
    made = await client.post(
        f"/v1/leads/{lead['id']}/deal",
        headers=rep,
        json={"name": "Cotton bales", "amount": "50000", "stage": "qualified"},
    )
    assert made.status_code == 200, made.text
    on_deal = f"{BASE}/deal/{made.json()['id']}/ask"
    for asked, about_it in (
        ("When was this deal created?", True),
        ("When was the lead created?", False),
    ):
        said = (await client.post(on_deal, headers=rep, json={"question": asked})).json()
        assert said["answer"].startswith("This deal was created on") is about_it, (asked, said)

    sent: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return _said("It was created on 9 Dec 2026, 12:30 am.")

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    asked = (await client.post(url, headers=rep, json=question)).json()
    assert asked["mode"] == "ai", asked
    facts = sent[0]["messages"][0]["content"]
    assert '"created": "9 Dec 2026, 12:30 am"' in facts


async def test_a_question_reads_the_email_and_phone_the_asker_may_see(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    made = await client.post(
        "/v1/leads",
        headers={**rep, "Idempotency-Key": "meena"},
        json={"name": "Meena Rao", "phone": "9876500221", "email": "meena@example.com"},
    )
    assert made.status_code == 201, made.text
    lead_id = int(made.json()["id"])
    sent: list[str] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        sent.append(messages[0]["content"])
        read.extend(m["content"] for m in messages if m["role"] == "tool")
        if replies:
            return replies.pop(0)
        return _said("Her email is meena@example.com and her phone is +919876500221.")

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    record = f"{BASE}/lead/{made.json()['id']}"

    async def ask() -> str:
        sent.clear()
        got = await client.post(
            f"{record}/ask", headers=rep, json={"question": "What is her email address?"}
        )
        assert got.status_code == 200, got.text
        return str(got.json()["answer"])

    read: list[str] = []

    async def in_chat() -> str:
        """The CRM assistant, which finds the lead by name and opens it."""
        read.clear()
        replies.append(_tool_call("get_record", {"kind": "lead", "id": lead_id}, 1))
        got = await client.post(
            "/v1/crm/analytics/assistant",
            headers=rep,
            json={"question": "What is the email and mobile number of Meena Rao?"},
        )
        assert got.status_code == 200 and got.json()["mode"] == "ai", got.text
        return str(got.json()["answer"])

    assert "meena@example.com" in await in_chat()
    assert '"email": "meena@example.com"' in read[0] and '"phone": "+919876500221"' in read[0]
    assert "hidden_from_this_role" not in read[0]
    assert "meena@example.com" in await ask()
    assert '"email": "meena@example.com"' in sent[0] and '"phone": "+919876500221"' in sent[0]
    assert '"hidden_from_this_role"' not in sent[0]
    # The brief has no use for them, so they are not sent for it.
    sent.clear()
    assert (await client.post(f"{record}/brief", headers=rep)).status_code == 200
    assert sent and "meena@example.com" not in sent[0] and "9876500221" not in sent[0]

    # Hidden from the rep's role: neither the model nor the answer has it, whatever it says.
    listed = (await client.get("/v1/field-access", headers=owner.headers)).json()
    agent = next(r["id"] for r in listed["roles"] if r["name"] == "agent")
    rules = {"fields": {"email": "hidden", "phone": "hidden"}}
    hidden = await client.put(f"/v1/field-access/{agent}", headers=owner.headers, json=rules)
    assert hidden.status_code == 200, hidden.text
    answer = await ask()
    assert "meena@example.com" not in answer and "9876500221" not in answer, answer
    assert "meena@example.com" not in sent[0] and "9876500221" not in sent[0]
    assert '"hidden_from_this_role": ["email", "phone"]' in sent[0]
    sent.clear()
    answer = await in_chat()
    assert "meena@example.com" not in answer and "9876500221" not in answer, answer
    assert '"hidden_from_this_role": ["email", "phone"]' in read[0]
    # Nor in the earlier answers of this chat, given before it was hidden.
    given = json.dumps([sent, read])
    assert "meena@example.com" not in given and "9876500221" not in given


async def test_text_of_the_record_reaches_the_model_as_the_asker_reads_it(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phone and Email hidden from a role: one typed into a requirement, a note, a call, a task, a
    name, a fact or an earlier answer is in nothing sent to the provider, not even half of it."""
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Meena Rao 98111 00001", "9876500221")
    who = {"i": int(lead["id"])}

    # A number across the length each text is cut to, besides a whole one.
    def across(at: int, whole: str, cut: str) -> str:
        start = f"Call {whole} or meena.{whole[-1]}@private.in. "
        return start + "x" * (at - len(start) - 7) + " " + cut

    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE leads SET requirement = :r WHERE id = :i"),
            who | {"r": across(500, "98111 00002", "9811100003")},
        )
    await _note(client, rep, lead["id"], across(300, "9811100004", "9811100005"))
    for done, subject, note in (
        (True, across(120, "9811100006", "9811100007"), across(240, "9811100008", "9811100009")),
        (False, "Ring +91 98111 00010\nRs. 4,000", ""),
    ):
        made = await client.post(
            "/v1/activities",
            headers=rep,
            json={
                "kind": "call",
                "subject": subject,
                "description": note,
                "contactId": lead["customerId"],
                "leadId": lead["id"],
                "dueAt": f"{_tomorrow_11()}:00+05:30",
            },
        )
        assert made.status_code == 201, made.text
        if done:
            async with admin_engine.begin() as db:
                await db.execute(
                    text("UPDATE crm_activities SET completed_at = now() WHERE id = :i"),
                    {"i": int(made.json()["id"])},
                )
    fact = await client.post(
        "/v1/knowledge/sources/fact",
        headers=owner.headers,
        json={"answer": "Meena Rao's poplin orders go through her brother on 9811100011."},
    )
    assert fact.status_code == 201, fact.text

    sent: list[str] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(request.content.decode())
        return replies.pop(0) if replies else _said("Meena can be reached on 98111 00010.")

    provider_transport(monkeypatch, respond)
    await _key(client, owner)
    record = f"{BASE}/lead/{lead['id']}"

    async def everything() -> str:
        """All that is sent for a brief, a draft, and a question and a change on both paths."""
        sent.clear()
        for path, body in (
            ("brief", None),
            ("draft", {"channel": "whatsapp"}),
            ("ask", {"question": "What do her poplin orders go through?"}),
        ):
            got = await client.post(f"{record}/{path}", headers=rep, json=body)
            assert got.status_code == 200, got.text
        for question in (
            "What do Meena's poplin orders go through?",
            "What are the follow-ups due tomorrow?",
        ):
            replies[:] = [
                _tool_call("get_record", {"kind": "lead", "id": who["i"]}, 1),
                _tool_call("search_records", {"query": "Meena"}, 2),
                _tool_call("list_records", {"kind": "lead"}, 3),
            ]
            got = await client.post(
                "/v1/crm/analytics/assistant", headers=rep, json={"question": question}
            )
            assert got.status_code == 200 and got.json()["mode"] == "ai", got.text
            assert not replies
        # What was looked up for a change is given again for the rest of the message.
        replies[:] = [
            _tool_call("get_record", {"kind": "lead", "id": who["i"]}, 1),
            _tool_call("propose_create_task", {"lead_id": who["i"], "due_at": _tomorrow_11()}, 2),
        ]
        mixed = {"question": "What does she want? Create a task to call Meena tomorrow at 11"}
        got = await client.post("/v1/crm/analytics/assistant", headers=rep, json=mixed)
        assert got.status_code == 200 and len(got.json()["proposals"]) == 1, got.text
        assert not replies
        return " ".join(sent).replace(" ", "").replace("-", "")

    # A role that may see them: they are there, the ones cut short as far as they go.
    seen = await everything()
    for n in (1, 2, 4, 6, 8, 10, 11):
        assert f"98111{n:05d}" in seen, n
    assert "Meenacanbereachedon9811100010" in seen  # An earlier turn's answer.
    assert "meena.2@private.in" in seen
    assert not any(gone in seen for gone in ("(phonehidden)", "(emailhidden)", '"hidden_from'))

    listed = (await client.get("/v1/field-access", headers=owner.headers)).json()
    agent = next(r["id"] for r in listed["roles"] if r["name"] == "agent")
    rules = {"fields": {"email": "hidden", "phone": "hidden"}}
    put = await client.put(f"/v1/field-access/{agent}", headers=owner.headers, json=rules)
    assert put.status_code == 200, put.text
    for _ in range(2):  # Again, with the first round among the earlier turns of the chat.
        read = await everything()
        assert "98111" not in read and "private.in" not in read, read
        assert "MeenaRao(phonehidden)" in read and "(emailhidden)" in read
        assert "brotheron(phonehidden)" in read

    # What the person types themselves is sent as typed, and can be saved.
    sent.clear()
    args = {"lead_id": who["i"], "email": "meena@new.in"}
    replies[:] = [_tool_call("propose_update_lead", args, 1)]
    typed = {"question": "Update her email to meena@new.in"}
    asked = await client.post(f"{record}/ask", headers=rep, json=typed)
    assert "Update her email to meena@new.in" in sent[0] and not replies, asked.text
    # A card worded with the name as the model read it takes the stored name.
    title = {"title": "Call Meena Rao (phone hidden)", "due_at": _tomorrow_11()}
    replies[:] = [_tool_call("propose_create_task", {"lead_id": who["i"], **title}, 1)]
    asked = await client.post(
        f"{record}/ask", headers=rep, json={"question": "Create a task to call her tomorrow at 11"}
    )
    done = await _approve(client, rep, asked.json()["proposals"][0]["id"])
    stored = await _rows(
        admin_engine,
        "SELECT subject FROM crm_activities WHERE id = :i",
        i=int(done["result"]["recordId"]),
    )
    assert stored == [("Call Meena Rao 98111 00001",)]


def test_a_task_and_chat_message_reach_the_model_as_shown() -> None:
    from janus_api.crm import field_security as fs
    from janus_api.crm.ai_record import Facts, facts_data
    from janus_api.crm.models import Activity, Contact
    from janus_api.whatsapp.models import Conversation

    at = datetime(2026, 12, 1, 9, 0, tzinfo=IST)
    task = Activity(
        id=3,
        kind="call",
        subject="Call Kavya, says Priya",
        description="",
        due_at=at,
        owner_hidden_text={"subject": "Call Kavya, says (owner hidden)"},
    )
    facts = Facts(
        kind="customer",
        id=2,
        title="Kavya",
        href="/customers/2",
        contact=Contact(name="Kavya", company="", do_not_contact=False, whatsapp_opt_in=False),
        tz="Asia/Kolkata",
        now=at,
        owner="Priya",
        lead=None,
        deal=None,
        tasks=[(task, "Priya")],
        notes=[(Activity(id=4, description="Budget ₹40,000", created_at=at), "Priya")],
        chat=Conversation(id=5, last_message_body="Mera number 98111 00013", last_message_at=at),
    )
    assert "98111 00013" in str(facts_data(facts)) and "₹40,000" in str(facts_data(facts))
    hidden = dict.fromkeys(("phone", "owner", "amount"), "hidden")
    with fs.use(fs.FieldPolicy(hidden)):
        read = str(facts_data(facts))
    assert "Mera number (phone hidden)" in read and "Budget ₹ (hidden)" in read
    assert "Priya" not in read and "says (owner hidden)" in read


async def test_the_assistant_reads_the_calls_and_notes_the_asker_may_see(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Asked what a customer said on a call, the assistant had only her requirement to answer
    from. Opening a lead or its deal now gives the calls and notes its page shows this person, or
    says that there are none."""
    owner, rep, rep_id, priya, priya_id = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Kavita Joshi", "9876500222")
    quiet = await _lead(client, rep, "Nisha Pillai", "9876500223")
    deal = await client.post(
        f"/v1/leads/{lead['id']}/deal",
        headers=rep,
        json={"name": "Linen order", "amount": "475000", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    said = "She said the PO waits on her director's signature. Ring 98111 00021."

    async def logged(kind: str, by: int, note: str, ago: int) -> None:
        async with admin_engine.begin() as db:
            await db.execute(
                text(
                    "INSERT INTO crm_activities (tenant_id, crm_id, lead_id, contact_id, kind,"
                    " subject, description, outcome_note, completed_at, due_at, assigned_to,"
                    " created_by) SELECT tenant_id, crm_id, id, contact_id, :k, 'With Kavita', '',"
                    " :n, now() - make_interval(hours => :h), now(), :u, :u"
                    " FROM leads WHERE id = :i"
                ),
                {"k": kind, "n": note, "h": ago, "u": by, "i": int(lead["id"])},
            )

    # The last call is older than everything else done since.
    await logged("call", rep_id, said, 9)
    for ago in range(1, 8):
        await logged("email", rep_id, f"Sent rate card {ago}", ago)
    await logged("call", priya_id, "Told Priya she may cancel", 2)
    await _note(client, rep, lead["id"], "Budget went from 2 lakh to 3 lakh.")

    read: list[dict[str, Any]] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        read.extend(json.loads(m["content"])["data"] for m in messages if m["role"] == "tool")
        pinned.append(messages[0]["content"])
        return replies.pop(0) if replies else _said("She is waiting on her director.")

    pinned: list[str] = []
    provider_transport(monkeypatch, respond)
    await _key(client, owner)

    async def opened(kind: str, rid: Any) -> dict[str, Any]:
        read.clear()
        replies[:] = [_tool_call("get_record", {"kind": kind, "id": int(rid)}, 1)]
        got = await client.post(
            "/v1/crm/analytics/assistant",
            headers=rep,
            json={"question": "What did she say on the last call?"},
        )
        assert got.status_code == 200 and got.json()["mode"] == "ai", got.text
        return read[-1]

    for kind, rid in (("lead", lead["id"]), ("deal", deal.json()["id"])):
        found = await opened(kind, rid)
        assert [c["note"] for c in found["calls"]] == [said], found
        assert [n["text"] for n in found["notes"]] == ["Budget went from 2 lakh to 3 lakh."]
        assert "Priya" not in json.dumps(found)
    none = await opened("lead", quiet["id"])
    assert none["calls"] == "No call the salesperson may see is logged here."
    assert none["notes"] == "No note is saved here."
    # The lead page's AI has that call too, and is told when there is none.
    for one, line in ((lead, said), (quiet, none["calls"])):
        pinned.clear()
        ask = {"question": "What did she say on the last call?"}
        await client.post(f"{BASE}/lead/{one['id']}/ask", headers=rep, json=ask)
        assert line in pinned[0], pinned[0]

    listed = (await client.get("/v1/field-access", headers=owner.headers)).json()
    agent = next(r["id"] for r in listed["roles"] if r["name"] == "agent")
    rules = {"fields": {"phone": "hidden", "owner": "hidden"}}
    put = await client.put(f"/v1/field-access/{agent}", headers=owner.headers, json=rules)
    assert put.status_code == 200, put.text
    found = await opened("lead", lead["id"])
    assert found["calls"][0]["note"].endswith("Ring (phone hidden).")
    assert not any("by" in row for row in (*found["calls"], *found["notes"]))


def test_a_phone_or_email_in_an_answer_is_the_one_the_model_was_given() -> None:
    from janus_api.crm.answer_figures import checked

    given = (
        'phone": "+919877777384", "email": "qa.r7a.meena.rao@example.com", requirement: "80 m,'
        ' call her assistant on 98111 31089", order 9000000001, second lead "+919811131090",'
        ' note "Numbers:\\n98333 00044 98444 00055"'
    )
    no_number = "(number left out: it is not in the record)"
    no_email = "(email left out: it is not in the record)"
    for answer, shown in (
        # Live, 27 Dec 2026: a digit of the record's number was lost.
        (
            "email **qa.r7a.meena.rao@example.com** — mobile **+91 98777 7384**.",
            "email **qa.r7a.meena.rao@example.com** — mobile **+919877777384**.",
        ),
        ("Call +91 98777 77384 or 9811131089.", None),
        ("Call 98111\u201131089.", "Call 98111-31089."),
        ("Mobile 09877777394", "Mobile +919877777384"),
        # Near two numbers, or none: which one is not guessed.
        ("Mobile 9811131080", f"Mobile {no_number}"),
        ("Mobile 98222 00011", f"Mobile {no_number}"),
        ("Write to qa.r7a.meena.ra@example.com.", "Write to qa.r7a.meena.rao@example.com."),
        ("Two: 9811131089 9877777384", None),
        ("Ask for 98333 00044 or 98444 00055", None),
        ("Write to someone@else.in", f"Write to {no_email}"),
        # Nothing else is a phone: amounts, dates, sizes, ids.
        ("₹9,87,65,432 on 2026-12-26 23:32 for lead #9876543", None),
        ("Order 9000000001, sizes 80 100 125 150 mm, [lead](/leads/9812345678)", None),
    ):
        assert checked(answer, given) == (shown or answer), answer


async def test_every_field_hidden_from_the_asker_is_named_as_hidden(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hidden deal value was taken out of what the assistant reads without a word, and it said
    that the value was empty."""
    owner, rep, _rep_id, _priya, _ = await _world(client, mailbox, admin_engine)
    lead = await _lead(client, rep, "Farah Khan", "9876500224")
    made = await client.post(
        f"/v1/leads/{lead['id']}/deal",
        headers=rep,
        json={"name": "Linen order", "amount": "475000", "stage": "new"},
    )
    assert made.status_code == 200, made.text
    deal_id = int(made.json()["id"])
    read: list[Any] = []
    system: list[str] = []
    replies: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        system.append(messages[0]["content"])
        read.extend(json.loads(m["content"])["data"] for m in messages if m["role"] == "tool")
        return replies.pop(0) if replies else _said("Her mobile is +91 98765 0022.")

    provider_transport(monkeypatch, respond)
    await _key(client, owner)

    async def ask(url: str, question: str, *script: httpx.Response) -> str:
        read.clear()
        system.clear()
        replies[:] = list(script)
        got = await client.post(url, headers=rep, json={"question": question})
        assert got.status_code == 200 and not replies, got.text
        return str(got.json()["answer"])

    chat = "/v1/crm/analytics/assistant"
    looks = (
        _tool_call("get_record", {"kind": "deal", "id": deal_id}, 1),
        _tool_call("search_records", {"query": "Farah"}, 2),
        _tool_call("list_records", {"kind": "deal"}, 3),
        _tool_call("crm_figures", {"measure": "pipeline"}, 4),
    )
    # Seen by this role: nothing is named, and the number is put right from the record.
    answer = await ask(chat, "What is her deal worth?", *looks)
    assert answer == "Her mobile is +919876500224."
    assert '"hidden_from_this_role"' not in json.dumps([read, system])
    assert "475000.00" in json.dumps(read)

    listed = (await client.get("/v1/field-access", headers=owner.headers)).json()
    agent = next(r["id"] for r in listed["roles"] if r["name"] == "agent")
    for fields, named in (
        (["amount"], ["amount (deal value)"]),
        (
            ["amount", "discount", "phone", "email", "gstin", "address", "score", "owner"],
            [
                *("address", "amount (deal value)", "discount", "email", "gstin", "owner"),
                *("phone", "score"),
            ],
        ),
    ):
        rules = {"fields": dict.fromkeys(fields, "hidden")}
        put = await client.put(f"/v1/field-access/{agent}", headers=owner.headers, json=rules)
        assert put.status_code == 200, put.text
        await ask(chat, "What is her deal worth?", *looks)
        for found in read[-4:]:
            one = found[0] if isinstance(found, list) else found
            assert one["hidden_from_this_role"] == named, found
        # So does the record a message names, and every page that has the record's own AI.
        line = f'"hidden_from_this_role": {json.dumps(named)}'
        await ask(chat, "What is the value of the deal Linen order?")
        assert line in system[0]
        for path in (f"lead/{lead['id']}", f"deal/{deal_id}", f"customer/{lead['customerId']}"):
            await ask(f"{BASE}/{path}/ask", "What is the deal worth?")
            assert line in system[0], path
            assert "475000" not in system[0]
        assert "never that it is empty" in system[0]
