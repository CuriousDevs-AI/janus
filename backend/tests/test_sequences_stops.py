# ruff: noqa: F811  (shared fixtures are imported, then used by name)
"""Sequences, P0-5: what stops a running sequence, read from the tables (the chat intake is not
changed). A reply on any channel (but not an out-of-office), STOP, a bounce, a won or lost deal,
a stage change and a booked meeting each stop it with their reason, both at send time and in the
periodic check; the report then counts it."""

from typing import Any

import httpx
import pytest

from janus_api.crm import sequences_runner
from janus_api.crm.sequences_runner import run_once
from janus_api.worker.service import run_once as ingest_once
from tests.test_chat_email import FakeSmtp, _mail, _mailbox, smtp  # noqa: F401
from tests.test_customer_chats import number  # noqa: F401
from tests.test_sequences import CALL, Kit, kit  # noqa: F401

LATER = {"kind": "whatsapp", "delayMinutes": 60 * 24 * 3, "config": {"text": "Following up"}}


async def _sweep(k: Kit, monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setattr(sequences_runner, "_next_sweep", 0.0)
    return await sequences_runner.sweep_once(k.n.worker)


async def _person(k: Kit, sid: str) -> dict[str, Any]:
    return (await k.people(sid))[0]


async def _started(k: Kit, phone: str, steps: list[dict[str, Any]] | None = None) -> str:
    """A lead from a customer's WhatsApp message, enrolled, with the first step done."""
    await k.n.customer_says(phone, "Hi, what are your prices?")
    lead = next(
        x
        for x in (await k.client.get("/v1/leads", headers=k.owner.headers)).json()
        if x["phone"] == "+" + phone
    )
    seq = await k.sequence(steps or [{"kind": "whatsapp", "config": {"text": "Hello!"}}, LATER])
    await k.enroll(seq["id"], lead["id"])
    assert await run_once(k.n.worker)
    return str(seq["id"])


async def test_a_whatsapp_reply_stops_it_and_shows_in_the_report(
    kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = await _started(kit, "919800003001")
    await kit.n.customer_says("919800003001", "Yes interested")
    assert await _sweep(kit, monkeypatch)
    person = await _person(kit, sid)
    assert person["status"] == "stopped" and person["stopReason"] == "replied"
    assert person["stopLabel"] == "Replied"
    report = (await kit.client.get(f"/v1/sequences/{sid}/report", headers=kit.owner.headers)).json()
    assert report["counts"]["replied"] == 1 and report["replyRate"] == 1.0
    assert report["steps"][0]["sent"] == 1 and report["steps"][0]["replied"] == 1
    assert report["stopReasons"] == [{"reason": "replied", "label": "Replied", "count": 1}]
    assert report["channels"] == [{"channel": "whatsapp", "sent": 1, "replied": 1, "failed": 0}]


async def test_a_reply_found_at_send_time_stops_before_anything_goes(kit: Kit) -> None:
    sid = await _started(kit, "919800003002")
    await kit.n.customer_says("919800003002", "Call me tomorrow")
    await kit.sql("UPDATE crm_sequence_enrollments SET next_step_at = now()")
    assert await run_once(kit.n.worker)
    assert (await _person(kit, sid))["stopReason"] == "replied"
    outbound = await kit.sql("SELECT count(*) FROM whatsapp_messages WHERE direction = 'outbound'")
    assert outbound[0] == 1  # only the first step


async def test_stop_on_whatsapp_is_an_opt_out(kit: Kit, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = await _started(kit, "919800003003")
    await kit.n.customer_says("919800003003", "STOP")
    assert await _sweep(kit, monkeypatch)
    assert (await _person(kit, sid))["stopReason"] == "opted_out"


async def test_an_email_reply_stops_a_whatsapp_sequence_but_an_out_of_office_does_not(
    kit: Kit, smtp: type[FakeSmtp], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = await _mailbox(kit.client, kit.owner)
    path = httpx.URL(box["callbackUrl"]).path
    lead = await kit.lead("Asha Rao", "9800003004", "asha@buyer.example")
    seq = await kit.sequence([{"kind": "whatsapp", "config": {"text": "Hi"}}, LATER])
    await kit.enroll(seq["id"], lead["id"])
    sid = str(seq["id"])
    mime = {"Content-Type": "message/rfc822"}
    away = _mail(message_id="<ooo@buyer.example>", body="I am on leave", auto=True)
    assert (await kit.client.post(path, content=away, headers=mime)).status_code == 200
    assert await ingest_once(kit.n.worker)
    assert not await _sweep(kit, monkeypatch)
    assert (await _person(kit, sid))["status"] == "active"
    real = _mail(message_id="<r1@buyer.example>", body="Please share the brochure")
    assert (await kit.client.post(path, content=real, headers=mime)).status_code == 200
    assert await ingest_once(kit.n.worker)
    assert await _sweep(kit, monkeypatch)
    assert (await _person(kit, sid))["stopReason"] == "replied"


async def test_a_bounce_stops_it_and_suppresses_the_address(
    kit: Kit, smtp: type[FakeSmtp], monkeypatch: pytest.MonkeyPatch
) -> None:
    box = await _mailbox(kit.client, kit.owner)
    path = httpx.URL(box["callbackUrl"]).path
    lead = await kit.lead("Wrong Mail", "9800003005", "nobody@buyer.example")
    seq = await kit.sequence([CALL, LATER])
    await kit.enroll(seq["id"], lead["id"])
    # The intake files the bounce under the contact it is about only when it can match the
    # sender, so this test files it the way a mail server's own address would arrive.
    await kit.sql(
        "UPDATE contacts SET email = 'mailer-daemon@buyer.example' "
        "WHERE email = 'nobody@buyer.example'"
    )
    bounce = _mail(
        sender="Mail Delivery System <MAILER-DAEMON@buyer.example>",
        subject="Undeliverable: Chairs",
        message_id="<b1@buyer.example>",
        body="Delivery has failed",
        auto=True,
    )
    assert (
        await kit.client.post(path, content=bounce, headers={"Content-Type": "message/rfc822"})
    ).status_code == 200
    assert await ingest_once(kit.n.worker)
    assert await _sweep(kit, monkeypatch)
    assert (await _person(kit, str(seq["id"])))["stopReason"] == "bounced"
    row = await kit.sql(
        "SELECT reason FROM suppression_list WHERE tenant_id = :t", t=kit.owner.tenant_id
    )
    assert row[0] == "bounce"


@pytest.mark.parametrize(
    ("stage", "reason", "rules"),
    [
        ("won", "deal_won", {}),
        ("lost", "deal_lost", {}),
        ("demo", "stage", {"stageChange": True}),
        ("proposal", "stage", {"stages": ["proposal"]}),
    ],
)
async def test_won_lost_and_stage_changes(
    kit: Kit, monkeypatch: pytest.MonkeyPatch, stage: str, reason: str, rules: dict[str, Any]
) -> None:
    lead = await kit.lead("Stage", "9800003006")
    stop_on = {"reply": True, "meeting": True, "dealWon": True, "dealLost": True, **rules}
    seq = await kit.sequence(
        [CALL],
        settings={
            "windowStart": "00:00",
            "windowEnd": "23:59",
            "days": [0, 1, 2, 3, 4, 5, 6],
            "stopOn": stop_on,
        },
    )
    await kit.enroll(seq["id"], lead["id"])
    # A stage this sequence does not care about changes nothing.
    await kit.sql("UPDATE leads SET stage = 'qualified' WHERE id = :l", l=int(lead["id"]))
    if not rules.get("stageChange"):
        assert not await _sweep(kit, monkeypatch)
    await kit.sql(
        "UPDATE leads SET stage = CAST(:s AS varchar), "
        "lost_category = CASE WHEN CAST(:s AS varchar) = 'lost' THEN 'price' END, "
        "lost_at = CASE WHEN CAST(:s AS varchar) = 'lost' THEN now() END WHERE id = :l",
        s=stage,
        l=int(lead["id"]),
    )
    await _sweep(kit, monkeypatch)
    assert (await _person(kit, str(seq["id"])))["stopReason"] == reason


async def test_a_booked_meeting_stops_it_unless_switched_off(
    kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    lead = await kit.lead("Meeting", "9800003007")
    keeps = await kit.sequence(
        [CALL],
        name="Keeps going",
        settings={
            "windowStart": "00:00",
            "windowEnd": "23:59",
            "days": [0, 1, 2, 3, 4, 5, 6],
            "stopOn": {"meeting": False},
        },
    )
    stops = await kit.sequence([CALL], name="Stops")
    await kit.enroll(keeps["id"], lead["id"])
    await kit.enroll(stops["id"], lead["id"])
    contact = await kit.sql("SELECT contact_id FROM leads WHERE id = :l", l=int(lead["id"]))
    made = await kit.client.post(
        "/v1/activities",
        headers=kit.owner.headers,
        json={
            "kind": "meeting",
            "subject": "Site visit",
            "leadId": lead["id"],
            "contactId": str(contact[0]),
        },
    )
    assert made.status_code == 201, made.text
    assert await _sweep(kit, monkeypatch)
    assert (await _person(kit, str(stops["id"])))["stopReason"] == "meeting"
    assert (await _person(kit, str(keeps["id"])))["status"] == "active"


async def test_people_can_be_paused_resumed_and_stopped_in_bulk(kit: Kit) -> None:
    seq = await kit.sequence([CALL])
    a = await kit.lead("A", "9800003008")
    b = await kit.lead("B", "9800003009")
    await kit.enroll(seq["id"], a["id"], b["id"])
    ids = [p["id"] for p in await kit.people(seq["id"])]
    h = kit.owner.headers
    paused = await kit.client.post(
        "/v1/sequence-enrollments/bulk", headers=h, json={"ids": ids, "action": "pause"}
    )
    assert paused.json() == {"changed": 2, "unchanged": 0}
    assert {p["status"] for p in await kit.people(seq["id"])} == {"paused"}
    # A paused person is not worked on by the worker.
    await kit.sql("UPDATE crm_sequence_enrollments SET next_step_at = now()")
    assert not await run_once(kit.n.worker)
    resumed = await kit.client.post(
        "/v1/sequence-enrollments/bulk", headers=h, json={"ids": ids[:1], "action": "resume"}
    )
    assert resumed.json()["changed"] == 1
    stopped = await kit.client.post(
        "/v1/sequence-enrollments/bulk", headers=h, json={"ids": ids, "action": "stop"}
    )
    assert stopped.json() == {"changed": 2, "unchanged": 0}
    assert {p["stopReason"] for p in await kit.people(seq["id"])} == {"manual"}


async def test_one_persons_reply_never_stops_anyone_else(
    kit: Kit, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet = await kit.lead("Quiet Buyer", "9800003010")
    sid = await _started(kit, "919800003011")
    await kit.enroll(sid, quiet["id"])
    await kit.n.customer_says("919800003011", "Yes, call me")
    assert await _sweep(kit, monkeypatch)
    people = {p["leadName"]: p for p in await kit.people(sid)}
    assert people["Buyer"]["stopReason"] == "replied"
    assert people["Quiet Buyer"]["status"] == "active"
