# ruff: noqa: F811  (shared fixtures are imported, then used by name)
"""Sequences, P0-4: the worker carries steps out as the restricted janus_worker role. A step puts
exactly one message in the chat outbox (key seq:{enrollment}:{step}) however often it runs; email
steps thread and carry the unsubscribe headers; call steps become the owner's activity and the
sequence waits for them; the send window and do-not-contact are checked at send time."""

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from janus_api.crm import sequences_runner
from janus_api.crm.sequences_runner import run_once
from janus_api.whatsapp.worker import run_once as send_once
from tests.conftest import Mailbox
from tests.test_chat_email import FakeSmtp, _mailbox, smtp  # noqa: F401
from tests.test_customer_chats import number  # noqa: F401
from tests.test_sequences import CALL, Kit, kit  # noqa: F401

IST = ZoneInfo("Asia/Kolkata")


async def _drain(k: Kit) -> int:
    ran = 0
    while await run_once(k.n.worker):
        ran += 1
        assert ran < 50
    return ran


async def _due_now(k: Kit) -> None:
    await k.sql(
        "UPDATE crm_sequence_enrollments SET next_step_at = now() - interval '1 second' "
        "WHERE status = 'active' AND wait_activity_id IS NULL"
    )


async def _outbound(k: Kit) -> list[Any]:
    async with k.n.admin.connect() as db:
        from sqlalchemy import text

        rows = await db.execute(
            text(
                "SELECT id, kind, body, client_key, payload, sender_id FROM whatsapp_messages "
                "WHERE direction = 'outbound' ORDER BY id"
            )
        )
        return list(rows.all())


async def test_a_whatsapp_text_inside_the_window_goes_exactly_once(kit: Kit) -> None:
    # The customer wrote in, so their 24-hour window is open: plain text may go.
    await kit.n.customer_says("919800002001", "Hello, I need 40 chairs")
    lead = next(
        x
        for x in (await kit.client.get("/v1/leads", headers=kit.owner.headers)).json()
        if x["phone"] == "+919800002001"
    )
    seq = await kit.sequence(
        [
            {
                "kind": "whatsapp",
                "config": {"text": "Hi {{contact.first_name}}, {{owner.name}} here."},
            }
        ]
    )
    added = await kit.enroll(seq["id"], lead["id"])
    eid = added["added"][0]["enrollmentId"]
    assert await _drain(kit) == 1
    # Running again, or crashing and retrying, adds nothing: the enrolment moved on.
    await kit.sql("UPDATE crm_sequence_enrollments SET status = 'active', current_step = 0")
    await _due_now(kit)
    await _drain(kit)
    rows = await _outbound(kit)
    assert len(rows) == 1
    assert rows[0].kind == "text" and rows[0].client_key == f"seq:{eid}:0"
    assert rows[0].body == "Hi Buyer, Owner here."
    assert rows[0].payload["workflow_name"] == "Sequence: Welcome drip"
    assert await send_once(kit.n.worker)
    assert kit.n.sent[-1]["text"]["body"] == "Hi Buyer, Owner here."
    chat = await kit.n.chat(kit.owner.headers, "919800002001")
    timeline = await kit.n.timeline(kit.owner.headers, chat["id"])
    out = next(r for r in timeline if r["direction"] == "outbound")
    assert out["automation"] == "Sequence: Welcome drip"
    person = (await kit.people(seq["id"]))[0]
    assert person["status"] == "completed"
    listed = (await kit.client.get("/v1/sequences", headers=kit.owner.headers)).json()
    assert listed[0]["counts"]["whatsappSent"] == 1


async def test_outside_the_window_an_approved_template_goes(kit: Kit) -> None:
    template = await kit.template("follow_up", body="Hi {{1}}, any update on {{2}}?")
    seq = await kit.sequence(
        [
            {
                "kind": "whatsapp",
                "templateId": template,
                "config": {
                    "text": "Only if they wrote today",
                    "parameters": ["contact.first_name", "contact.company"],
                },
            }
        ]
    )
    lead = await kit.lead("Ravi Kumar", "9800002002")
    await kit.sql("UPDATE contacts SET company = 'Ravi Steels' WHERE phone_e164 = '+919800002002'")
    await kit.enroll(seq["id"], lead["id"])
    assert await _drain(kit) == 1
    rows = await _outbound(kit)
    assert rows[0].kind == "template" and rows[0].body == "Hi Ravi, any update on Ravi Steels?"
    params = rows[0].payload["template"]["components"][0]["parameters"]
    assert [p["text"] for p in params] == ["Ravi", "Ravi Steels"]
    # Without an opt-in the template step is skipped (with the reason), not sent.
    quiet = await kit.lead("Quiet", "9800002003", opt_in=False)
    seq2 = await kit.sequence(
        [{"kind": "whatsapp", "config": {"text": "Hello"}}, CALL], name="Text first"
    )
    await kit.enroll(seq2["id"], quiet["id"])
    await _drain(kit)
    report = (
        await kit.client.get(f"/v1/sequences/{seq2['id']}/report", headers=kit.owner.headers)
    ).json()
    assert report["steps"][0]["skipped"] == 1 and report["steps"][1]["tasksCreated"] == 1


async def test_email_steps_thread_and_carry_the_unsubscribe_link(
    kit: Kit, smtp: type[FakeSmtp]
) -> None:
    box = await _mailbox(kit.client, kit.owner)
    first = await kit.template(
        "Intro",
        channel="email",
        subject="Chairs for {{contact.company}}",
        body="Hi {{contact.first_name}},\nPrices attached.",
    )
    second = await kit.template("Nudge", channel="email", subject="ignored", body="Any questions?")
    seq = await kit.sequence(
        [
            {"kind": "email", "templateId": first},
            {"kind": "email", "templateId": second, "config": {"threaded": True}},
        ],
        settings={
            "windowStart": "00:00",
            "windowEnd": "23:59",
            "days": [0, 1, 2, 3, 4, 5, 6],
            "mailboxId": box["id"],
        },
    )
    lead = await kit.lead("Asha Rao", "9800002004", "asha@buyer.example")
    await kit.sql(
        "UPDATE contacts SET company = 'Rao Interiors' WHERE email = 'asha@buyer.example'"
    )
    await kit.enroll(seq["id"], lead["id"])
    assert await _drain(kit) == 2
    rows = [r for r in await _outbound(kit) if r.kind == "email"]
    assert [r.payload["subject"] for r in rows] == [
        "Chairs for Rao Interiors",
        "Re: Chairs for Rao Interiors",
    ]
    assert rows[1].payload["in_reply_to"] == rows[0].payload["message_id"]
    for r in rows:
        assert "/unsubscribe/" in r.payload["text"]
        assert r.payload["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        assert r.payload["headers"]["List-Unsubscribe"].startswith("<http")
    assert rows[0].payload["text"].startswith("Hi Asha,\nPrices attached.")
    while await send_once(kit.n.worker):
        pass
    assert [m["Subject"] for m in smtp.sent] == [
        "Chairs for Rao Interiors",
        "Re: Chairs for Rao Interiors",
    ]
    for mail in smtp.sent:
        assert mail["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        url = mail["List-Unsubscribe"].strip("<>")
        assert "/v1/unsubscribe/" in url
    # The one-click address takes a POST from a mail app, with no sign-in.
    one_click = await kit.client.post(httpx.URL(url).path)
    assert one_click.status_code == 200, one_click.text


async def test_a_call_step_waits_until_the_call_is_logged(kit: Kit) -> None:
    await kit.n.customer_says("919800002005", "Call me please")
    lead = next(
        x
        for x in (await kit.client.get("/v1/leads", headers=kit.owner.headers)).json()
        if x["phone"] == "+919800002005"
    )
    seq = await kit.sequence(
        [
            {
                "kind": "call",
                "config": {
                    "subject": "Call {{contact.first_name}}",
                    "instructions": "Ask about size",
                },
            },
            {"kind": "whatsapp", "delayMinutes": 0, "config": {"text": "Thanks for the call!"}},
        ]
    )
    await kit.enroll(seq["id"], lead["id"])
    assert await _drain(kit) == 1
    queue = (await kit.client.get("/v1/sequences/queue", headers=kit.owner.headers)).json()
    assert len(queue) == 1 and queue[0]["subject"] == "Call Buyer"
    assert queue[0]["instructions"].startswith("Ask about size")
    activity = await kit.sql(
        "SELECT kind, source, source_key, assigned_to FROM crm_activities WHERE id = :i",
        i=int(queue[0]["activityId"]),
    )
    assert activity.kind == "call" and activity.source == "sequence"
    assert activity.source_key.startswith("seq:")
    # Waiting: nothing more happens until the call is logged.
    await kit.sql("UPDATE crm_sequence_enrollments SET next_step_at = now()")
    assert await _drain(kit) == 0
    assert [r for r in await _outbound(kit)] == []
    person = (await kit.people(seq["id"]))[0]
    assert person["waitingOnTask"] is True
    logged = await kit.client.post(
        f"/v1/sequence-tasks/{queue[0]['activityId']}/outcome",
        headers=kit.owner.headers,
        json={"outcome": "connected", "note": "Wants 40"},
    )
    assert logged.status_code == 200 and logged.json() == {"status": "continues"}
    assert await _drain(kit) >= 1
    await _due_now(kit)
    await _drain(kit)
    rows = await _outbound(kit)
    assert [r.body for r in rows] == ["Thanks for the call!"]
    report = (
        await kit.client.get(f"/v1/sequences/{seq['id']}/report", headers=kit.owner.headers)
    ).json()
    assert report["steps"][0]["tasksCreated"] == 1 and report["steps"][0]["tasksDone"] == 1


async def test_not_interested_stops_the_sequence(kit: Kit) -> None:
    lead = await kit.lead("Nope", "9800002006")
    seq = await kit.sequence([CALL, {"kind": "whatsapp", "config": {"text": "x"}}])
    await kit.enroll(seq["id"], lead["id"])
    await _drain(kit)
    task = (await kit.client.get("/v1/sequences/queue", headers=kit.owner.headers)).json()[0]
    done = await kit.client.post(
        f"/v1/sequence-tasks/{task['activityId']}/outcome",
        headers=kit.owner.headers,
        json={"outcome": "not_interested"},
    )
    assert done.json() == {"status": "stopped"}
    person = (await kit.people(seq["id"]))[0]
    assert person["stopReason"] == "not_interested"


async def test_outside_the_send_window_the_step_moves_to_the_next_morning(kit: Kit) -> None:
    lead = await kit.lead("Night", "9800002007")
    now_ist = datetime.now(IST)
    # A window that is certainly closed now: one hour that started two hours ago.
    start = (now_ist - timedelta(hours=2)).strftime("%H:00")
    end = (now_ist - timedelta(hours=1)).strftime("%H:00")
    # Before 2 am the window "two hours ago" began yesterday, so it next opens tonight, not
    # tomorrow: the check below only holds once today's window has passed.
    if end <= start or now_ist.hour < 2:
        pytest.skip("Too close to midnight for this window")
    seq = await kit.sequence(
        [CALL], settings={"windowStart": start, "windowEnd": end, "days": [0, 1, 2, 3, 4, 5, 6]}
    )
    await kit.enroll(seq["id"], lead["id"])
    await _due_now(kit)
    assert await _drain(kit) == 1
    person = (await kit.people(seq["id"]))[0]
    moved = datetime.fromisoformat(person["nextStepAt"]).astimezone(IST)
    assert moved.date() == (now_ist + timedelta(days=1)).date()
    assert moved.strftime("%H:%M") == start
    assert person["currentStep"] == 0


async def test_do_not_contact_set_after_enrolling_stops_at_send_time(kit: Kit) -> None:
    lead = await kit.lead("Later DND", "9800002008")
    seq = await kit.sequence([{"kind": "whatsapp", "config": {"text": "Hello"}}])
    await kit.enroll(seq["id"], lead["id"])
    await kit.sql("UPDATE contacts SET do_not_contact = true WHERE phone_e164 = '+919800002008'")
    assert await _drain(kit) == 1
    assert await _outbound(kit) == []
    person = (await kit.people(seq["id"]))[0]
    assert person["status"] == "stopped" and person["stopReason"] == "dnd"


async def test_a_missing_template_pauses_the_person_and_says_why(kit: Kit) -> None:
    template = await kit.template("vanishing")
    lead = await kit.lead("Pause me", "9800002009")
    seq = await kit.sequence(
        [
            {
                "kind": "whatsapp",
                "templateId": template,
                "config": {"parameters": ["contact.first_name"]},
            }
        ]
    )
    await kit.enroll(seq["id"], lead["id"])
    kit.templates.clear()  # Meta no longer lists it as approved.
    assert await _drain(kit) == 1
    person = (await kit.people(seq["id"]))[0]
    assert person["status"] == "paused" and person["pauseReason"] == "template_unavailable"
    assert await _outbound(kit) == []


async def test_the_worker_only_ever_touches_its_claimed_company(
    kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = await kit.lead("Mine", "9800002010")
    seq = await kit.sequence([CALL])
    await kit.enroll(seq["id"], lead["id"])
    # The worker role cannot read sequence rows without a company context.
    async with kit.n.worker() as db:
        from sqlalchemy import text

        seen = await db.scalar(text("SELECT count(*) FROM crm_sequence_enrollments"))
        assert seen == 0
    monkeypatch.setattr(sequences_runner, "_next_sweep", 0.0)
    assert await _drain(kit) == 1
    assert not await sequences_runner.sweep_once(kit.n.worker)
    tasks = await kit.sql(
        "SELECT count(*), min(tenant_id) FROM crm_activities WHERE source = 'sequence'"
    )
    assert tuple(tasks) == (1, kit.owner.tenant_id)


def test_only_the_unsubscribe_headers_reach_the_mail() -> None:
    from janus_api.whatsapp.providers.base import Account
    from janus_api.whatsapp.providers.email import build

    account = Account("email", "", "", "", "", {"from_address": "sales@shop.example"})
    base = {"to": "asha@buyer.example", "subject": "Hi", "message_id": "<m@shop.example>"}
    good = build(
        account,
        {
            **base,
            "headers": {
                "List-Unsubscribe": "<https://api.example/v1/unsubscribe/1:2:email:ab>",
                "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                "Bcc": "spy@evil.example",
                "X-Anything": "no",
            },
        },
        None,
    )
    assert good["List-Unsubscribe"] == "<https://api.example/v1/unsubscribe/1:2:email:ab>"
    assert good["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert good["Bcc"] is None and good["X-Anything"] is None
    bad = build(
        account,
        {
            **base,
            "headers": {
                "List-Unsubscribe": "<https://a.example>\r\nBcc: spy@evil.example",
                "List-Unsubscribe-Post": "List-Unsubscribe=Something-Else",
            },
        },
        None,
    )
    assert bad["List-Unsubscribe"] is None and bad["List-Unsubscribe-Post"] is None
    assert bad["Bcc"] is None
    assert build(account, base, None)["List-Unsubscribe"] is None


async def test_a_hidden_owner_is_hidden_in_call_step_text_and_the_queue(
    kit: Kit, mailbox: Mailbox
) -> None:
    from tests.helpers import accept_new, invite

    client, owner = kit.client, kit.owner
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "admin")
    put = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"owner": "hidden"}}
    )
    assert put.status_code == 200, put.text
    hook = await client.post(
        "/v1/developers/webhooks",
        headers=admin,
        json={"url": "https://hooks.example.com/admin", "events": ["task.completed"]},
    )
    assert hook.status_code == 201, hook.text
    # The owner shares a word with the customer's name: only what {{owner.*}} wrote is hidden.
    await kit.sql("UPDATE users SET name = 'Kiran' WHERE email = :e", e=owner.email)
    lead = await kit.lead("Kiran Textiles", "9811166601")
    call = {
        "subject": "Call {{contact.full_name}} for {{owner.name}}",
        "instructions": "Ask {{owner.email}}; Kiran Textiles wants a discount",
    }
    seq = await kit.sequence([{"kind": "call", "config": call}])
    await kit.enroll(seq["id"], lead["id"])
    assert await _drain(kit) == 1

    people = ("ownerId", "ownerName", "assignedTo", "assigneeName", "createdBy")
    for who, shown in ((owner.headers, True), (admin, False)):
        [item] = (
            await client.get("/v1/sequences/queue", headers=who, params={"everyone": "true"})
        ).json()
        task = (await client.get(f"/v1/activities/{item['activityId']}", headers=who)).json()
        assert task["contactName"] == "Kiran Textiles"
        assert (owner.email in item["instructions"]) is shown, item
        assert ("assignedTo" in item and "assignedName" in item) is shown, item
        assert all((k in task) is shown for k in people), task
        if shown:
            assert task["subject"] == item["subject"] == "Call Kiran Textiles for Kiran"
        else:
            assert task["subject"] == item["subject"] == "Call Kiran Textiles for (owner hidden)"
            assert item["instructions"].startswith(
                "Ask (owner hidden); Kiran Textiles wants a discount"
            )

    done = await client.post(
        f"/v1/activities/{item['activityId']}/complete",
        headers=owner.headers,
        json={"outcome": "connected"},
    )
    assert done.status_code == 200, done.text
    sent = await kit.sql("SELECT payload FROM webhook_deliveries WHERE event = 'task.completed'")
    assert sent is not None
    assert sent.payload["data"]["task"]["subject"] == "Call Kiran Textiles for (owner hidden)"
    assert "assignedTo" not in sent.payload["data"]["task"]


async def test_a_task_keeps_its_owner_hidden_text_through_edits_follow_ups_and_search(
    kit: Kit, mailbox: Mailbox
) -> None:
    from tests.helpers import accept_new, invite

    client, owner = kit.client, kit.owner
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "admin")
    put = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"owner": "hidden"}}
    )
    assert put.status_code == 200, put.text
    await kit.sql("UPDATE users SET name = 'Kiran' WHERE email = :e", e=owner.email)
    first, second = (
        await kit.lead("Kiran Textiles", "9811166602"),
        await kit.lead("Asha", "9811166603"),
    )
    seq = await kit.sequence(
        [{"kind": "call", "config": {"subject": "Call {{contact.full_name}} for {{owner.name}}"}}]
    )
    plain = await kit.sequence(
        [{"kind": "call", "config": {"subject": "Call {{contact.full_name}}"}}], name="Plain"
    )
    await kit.enroll(seq["id"], first["id"])
    await kit.enroll(plain["id"], second["id"])
    assert await _drain(kit) == 2
    masked = await kit.sql(
        "SELECT id FROM crm_activities WHERE lead_id = :l AND source = 'sequence'",
        l=int(first["id"]),
    )
    # A task written with nothing about the owner has no copy: SQL NULL, not a JSON null.
    none = await kit.sql(
        "SELECT owner_hidden_text IS NULL AS empty FROM crm_activities"
        " WHERE lead_id = :l AND source = 'sequence'",
        l=int(second["id"]),
    )
    assert none.empty

    async def subject(who: dict[str, str], activity: int) -> str:
        got = await client.get(f"/v1/activities/{activity}", headers=who)
        assert got.status_code == 200, got.text
        return str(got.json()["subject"])

    # The owner's form save (same subject and description, a new due date) keeps the copy.
    task = (await client.get(f"/v1/activities/{masked.id}", headers=owner.headers)).json()
    saved = await client.patch(
        f"/v1/activities/{masked.id}",
        headers=owner.headers,
        json={
            "subject": task["subject"],
            "description": task["description"],
            "dueAt": (datetime.now(IST) + timedelta(days=2)).isoformat(),
            "priority": "high",
        },
    )
    assert saved.status_code == 200, saved.text
    assert await subject(admin, masked.id) == "Call Kiran Textiles for (owner hidden)"
    assert await subject(owner.headers, masked.id) == "Call Kiran Textiles for Kiran"

    # Search matches the text each person reads.
    async def found(who: dict[str, str], q: str) -> list[str]:
        got = await client.get("/v1/activities", headers=who, params={"q": q, "scope": "all"})
        assert got.status_code == 200, got.text
        return [a["id"] for a in got.json()]

    assert await found(admin, "for Kiran") == []
    assert await found(admin, "for (owner hidden)") == [str(masked.id)]
    assert await found(owner.headers, "for Kiran") == [str(masked.id)]

    # A follow-up with no subject of its own takes this one's with its copy.
    done = await client.post(
        f"/v1/activities/{masked.id}/complete",
        headers=owner.headers,
        json={"outcome": "connected", "next": {"kind": "call"}},
    )
    assert done.status_code == 200, done.text
    after = int(done.json()["nextActivityId"])
    assert await subject(admin, after) == "Call Kiran Textiles for (owner hidden)"
    assert await subject(owner.headers, after) == "Call Kiran Textiles for Kiran"

    # The owner rewriting the subject drops its copy, as SQL NULL.
    changed = await client.patch(
        f"/v1/activities/{after}", headers=owner.headers, json={"subject": "Call Kiran Textiles"}
    )
    assert changed.status_code == 200, changed.text
    assert await subject(admin, after) == "Call Kiran Textiles"
    gone = await kit.sql(
        "SELECT owner_hidden_text IS NULL AS empty FROM crm_activities WHERE id = :i", i=after
    )
    assert gone.empty
