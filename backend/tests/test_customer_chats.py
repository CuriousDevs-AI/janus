"""Customer chats, phase 1 (docs/plans/customer-chats.md): every chat has a lead and one person,
routing follows the order owner → rules → round-robin → queue, collaborators and notes stay with
the team, statuses and STOP behave, and the live feed only carries what a person may see."""

import hashlib
import hmac
import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import time
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.core.config import get_settings
from janus_api.whatsapp import meta
from janus_api.whatsapp.worker import run_once as send_once
from janus_api.whatsapp.worker import wake_once
from janus_api.worker.service import run_once as ingest_once
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

SECRET = "local-meta-app-secret"


@dataclass
class Number:
    client: httpx.AsyncClient
    owner: Account
    callback: str
    worker: async_sessionmaker[AsyncSession]
    admin: AsyncEngine
    sent: list[dict[str, Any]]
    count: int = 0

    async def customer_says(self, phone: str, body: str) -> None:
        """A signed Meta webhook with one customer message, then the worker processes it."""
        self.count += 1
        payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "987654321",
                    "changes": [
                        {
                            "field": "messages",
                            "value": {
                                "metadata": {"phone_number_id": "123456789"},
                                "contacts": [{"wa_id": phone, "profile": {"name": "Buyer"}}],
                                "messages": [
                                    {
                                        "id": f"wamid.in-{self.count}-{phone}",
                                        "from": phone,
                                        "timestamp": str(int(time())),
                                        "type": "text",
                                        "text": {"body": body},
                                    }
                                ],
                            },
                        }
                    ],
                }
            ],
        }
        raw = json.dumps(payload).encode()
        signature = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        sent = await self.client.post(
            self.callback, content=raw, headers={"X-Hub-Signature-256": "sha256=" + signature}
        )
        assert sent.status_code == 200, sent.text
        assert await ingest_once(self.worker)

    async def chat(self, headers: dict[str, str], phone: str) -> dict[str, Any]:
        rows = (
            await self.client.get("/v1/whatsapp/conversations?limit=100", headers=headers)
        ).json()
        return next(r for r in rows if r["phone"] == "+" + phone)

    async def timeline(self, headers: dict[str, str], chat_id: str) -> list[dict[str, Any]]:
        got = await self.client.get(
            f"/v1/whatsapp/conversations/{chat_id}/messages", headers=headers
        )
        assert got.status_code == 200, got.text
        return list(got.json())

    async def sql(self, statement: str, **values: object) -> Any:
        async with self.admin.begin() as db:
            result = await db.execute(text(statement), values)
            return result.first() if result.returns_rows else None


@pytest.fixture
async def number(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    admin_engine: AsyncEngine,
) -> AsyncIterator[Number]:
    sent: list[dict[str, Any]] = []

    async def fake_meta(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        if path.endswith("phone_numbers"):
            return {
                "data": [
                    {"id": "123456789", "display_phone_number": "+91", "verified_name": "Shop"}
                ]
            }
        sent.append(kwargs["payload"])
        return {"messages": [{"id": f"wamid.out-{len(sent)}"}]}

    monkeypatch.setattr(get_settings(), "meta_graph_version", "v99.0")
    monkeypatch.setattr(meta, "request", fake_meta)
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    owner = await signup(client, mailbox)
    made = await client.put(
        "/v1/whatsapp/connection",
        headers=owner.headers,
        json={
            "wabaId": "987654321",
            "phoneNumberId": "123456789",
            "accessToken": "test-access-token-for-meta",
            "appSecret": SECRET,
        },
    )
    assert made.status_code == 200, made.text
    callback = httpx.URL(made.json()["callbackUrl"]).path
    verified = await client.get(
        callback,
        params={
            "hub.mode": "subscribe",
            "hub.challenge": "1",
            "hub.verify_token": made.json()["verifyToken"],
        },
    )
    assert verified.status_code == 200
    yield Number(
        client,
        owner,
        callback,
        async_sessionmaker(engine, expire_on_commit=False),
        admin_engine,
        sent,
    )
    await engine.dispose()


async def _rep(number: Number, mailbox: Mailbox, address: str) -> tuple[dict[str, str], int]:
    headers = await accept_new(
        number.client, await invite(number.client, mailbox, number.owner, address)
    )
    me = (await number.client.get("/v1/me", headers=headers)).json()
    return headers, int(me["user"]["id"])


async def _rotate(number: Number, *user_ids: int) -> None:
    """The default workspace hands work out in turn to these people."""
    await number.sql(
        "UPDATE crm_workspaces SET assignment_mode = 'round_robin', assignment_members = :m "
        "WHERE tenant_id = :t",
        m=list(user_ids),
        t=number.owner.tenant_id,
    )


async def test_a_new_chat_is_a_new_lead_with_an_owner_and_says_why(
    number: Number, mailbox: Mailbox
) -> None:
    rep, rep_id = await _rep(number, mailbox, "rep@example.com")
    await _rotate(number, rep_id)
    await number.customer_says("919800000001", "Price for 50 chairs?")

    chat = await number.chat(number.owner.headers, "919800000001")
    assert chat["assignedUserId"] == str(rep_id) and chat["leadId"] and chat["crmId"]
    lead = await number.sql(
        "SELECT owner_id, crm_id, source FROM leads WHERE id = :i", i=int(chat["leadId"])
    )
    assert lead.owner_id == rep_id and lead.source == "whatsapp"
    events = [m for m in await number.timeline(rep, chat["id"]) if m["direction"] == "system"]
    # The lead went to the rep by round-robin, so the chat follows its owner.
    assert events[-1]["body"].startswith("Assigned to ") and events[-1]["event"] == "assigned"

    # The same customer again: same lead, same person, no new system line.
    await number.customer_says("919800000001", "Also 10 tables")
    again = await number.chat(rep, "919800000001")
    assert again["leadId"] == chat["leadId"] and again["assignedUserId"] == str(rep_id)
    count = await number.sql(
        "SELECT count(*) AS n FROM leads WHERE tenant_id = :t", t=number.owner.tenant_id
    )
    assert count.n == 1
    assert len(
        [m for m in await number.timeline(rep, chat["id"]) if m["direction"] == "system"]
    ) == len(events)


async def test_routing_order_owner_then_rules_then_round_robin_then_queue(
    number: Number, mailbox: Mailbox
) -> None:
    neha, neha_id = await _rep(number, mailbox, "neha@example.com")
    amit, amit_id = await _rep(number, mailbox, "amit@example.com")

    # The new lead would go to the number's owner (the source owner); they are away and no
    # rotation is set, so the chat waits in Unassigned, visible to the team, and says so.
    await number.client.put(
        "/v1/whatsapp/agent-status", headers=number.owner.headers, json={"status": "away"}
    )
    await number.customer_says("919800000010", "hello")
    queued = await number.chat(neha, "919800000010")
    assert queued["assignedUserId"] is None
    assert "Unassigned" in (await number.timeline(neha, queued["id"]))[-1]["body"]
    views = (await number.client.get("/v1/whatsapp/views", headers=neha)).json()
    assert views["unassigned"] == 1 and views["mine"] == 0

    # Replying takes it.
    reply = await number.client.post(
        f"/v1/whatsapp/conversations/{queued['id']}/messages",
        headers={**neha, "Idempotency-Key": "take-1"},
        json={"kind": "text", "body": "Hi, Neha here"},
    )
    assert reply.status_code == 202, reply.text
    taken = await number.chat(neha, "919800000010")
    assert taken["assignedUserId"] == str(neha_id)
    assert (await number.timeline(neha, queued["id"]))[-1]["body"].endswith("who replied first")

    # A keyword rule beats round-robin.
    rules = await number.client.put(
        "/v1/whatsapp/routing",
        headers=number.owner.headers,
        json={"rules": [{"keyword": "bulk order", "userId": str(amit_id)}]},
    )
    assert rules.status_code == 200, rules.text
    await _rotate(number, neha_id)
    await number.customer_says("919800000011", "I want a BULK ORDER of steel")
    ruled = await number.chat(amit, "919800000011")
    assert ruled["assignedUserId"] == str(amit_id)
    assert "rule" in (await number.timeline(amit, ruled["id"]))[-1]["body"]

    # Away people get nothing new; the next available one in the rotation does.
    await _rotate(number, neha_id, amit_id)
    away = await number.client.put(
        "/v1/whatsapp/agent-status", headers=neha, json={"status": "away", "maxOpen": 0}
    )
    assert away.json()["status"] == "away"
    await number.customer_says("919800000012", "need help")
    assert (await number.chat(amit, "919800000012"))["assignedUserId"] == str(amit_id)

    # The lead's owner comes first when available: the customer above is now Amit's lead.
    await number.client.put(
        "/v1/whatsapp/agent-status", headers=neha, json={"status": "available", "maxOpen": 0}
    )
    await number.client.patch(
        f"/v1/whatsapp/conversations/{(await number.chat(amit, '919800000012'))['id']}/status",
        headers=amit,
        json={"status": "closed", "reason": "resolved"},
    )
    await number.customer_says("919800000012", "one more thing")
    back = await number.chat(amit, "919800000012")
    assert back["status"] == "open" and back["assignedUserId"] == str(amit_id)


async def test_notes_are_never_sent_and_mentions_bring_people_in(
    number: Number, mailbox: Mailbox
) -> None:
    rep, rep_id = await _rep(number, mailbox, "rep@example.com")
    other, other_id = await _rep(number, mailbox, "other@example.com")
    await _rotate(number, rep_id)
    await number.customer_says("919800000020", "Is GST included?")
    chat = await number.chat(rep, "919800000020")
    # The other rep cannot see the rep's chat...
    assert (
        await number.client.get(f"/v1/whatsapp/conversations/{chat['id']}", headers=other)
    ).status_code == 404

    note = await number.client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/notes",
        headers=rep,
        json={"body": "Can you confirm the GST rate?", "mentions": [str(other_id)]},
    )
    assert note.status_code == 201, note.text
    assert note.json()["direction"] == "note" and note.json()["status"] == "internal"
    # ...until mentioned: now a collaborator, in their Collaborating and Mentions views.
    seen = await number.client.get(f"/v1/whatsapp/conversations/{chat['id']}", headers=other)
    assert seen.status_code == 200
    assert [m["userId"] for m in seen.json()["members"]] == [str(other_id)]
    views = (await number.client.get("/v1/whatsapp/views", headers=other)).json()
    assert views["collaborating"] == 1 and views["mentions"] == 1

    # The send queue never takes a note, and the database refuses a sendable one.
    assert not await send_once(number.worker)
    assert number.sent == []
    with pytest.raises(IntegrityError):
        await number.sql(
            "UPDATE whatsapp_messages SET status = 'queued' WHERE id = :i", i=int(note.json()["id"])
        )

    # Leaving works for yourself; removing someone else needs write access (agents have it).
    left = await number.client.delete(
        f"/v1/whatsapp/conversations/{chat['id']}/members/{other_id}", headers=other
    )
    assert left.status_code == 200 and left.json() is None  # no longer theirs to see
    bodies = [m["body"] for m in await number.timeline(rep, chat["id"])]
    assert any("mentioned in a note" in b for b in bodies) and bodies[-1].endswith("left the chat")


async def test_snooze_close_reopen_and_stop(number: Number, mailbox: Mailbox) -> None:
    rep, rep_id = await _rep(number, mailbox, "rep@example.com")
    await _rotate(number, rep_id)
    await number.customer_says("919800000030", "Call me next week")
    chat = await number.chat(rep, "919800000030")
    path = f"/v1/whatsapp/conversations/{chat['id']}"

    needs_time = await number.client.patch(
        f"{path}/status", headers=rep, json={"status": "snoozed"}
    )
    assert needs_time.json()["error"]["code"] == "snooze_time_required"
    later = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    snoozed = await number.client.patch(
        f"{path}/status", headers=rep, json={"status": "snoozed", "snoozeUntil": later}
    )
    assert snoozed.json()["status"] == "snoozed"
    assert not await wake_once(number.worker)  # not due yet
    await number.sql(
        "UPDATE whatsapp_conversations SET snoozed_until = now() - interval '1 minute' "
        "WHERE id = :i",
        i=int(chat["id"]),
    )
    assert await wake_once(number.worker)
    assert (await number.client.get(path, headers=rep)).json()["status"] == "open"

    no_reason = await number.client.patch(f"{path}/status", headers=rep, json={"status": "closed"})
    assert no_reason.json()["error"]["code"] == "close_reason_required"
    closed = await number.client.patch(
        f"{path}/status", headers=rep, json={"status": "closed", "reason": "deal_won"}
    )
    assert closed.json()["status"] == "closed" and closed.json()["closedReason"] == "deal_won"
    await number.customer_says("919800000030", "Thanks! One more question")
    reopened = (await number.client.get(path, headers=rep)).json()
    assert reopened["status"] == "open" and reopened["closedReason"] is None

    await number.customer_says("919800000030", "STOP")
    stopped = (await number.client.get(path, headers=rep)).json()
    assert stopped["optedOut"] and not stopped["whatsappOptIn"]
    blocked = await number.client.post(
        f"{path}/messages",
        headers={**rep, "Idempotency-Key": "after-stop"},
        json={"kind": "text", "body": "Wait!"},
    )
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "opted_out"
    await number.customer_says("919800000030", "start")
    assert not (await number.client.get(path, headers=rep)).json()["optedOut"]
    events = [m["event"] for m in await number.timeline(rep, chat["id"]) if m["event"]]
    assert {"status", "reopened", "opt_out", "opt_in"} <= set(events)


async def test_a_won_customer_writing_again_is_a_new_enquiry_unless_set_to_reopen(
    number: Number, mailbox: Mailbox
) -> None:
    await number.customer_says("919800000040", "First order")
    first = await number.chat(number.owner.headers, "919800000040")
    await number.sql("UPDATE leads SET stage = 'won' WHERE id = :i", i=int(first["leadId"]))
    await number.customer_says("919800000040", "Second order please")
    second = await number.chat(number.owner.headers, "919800000040")
    assert second["leadId"] != first["leadId"] and second["id"] == first["id"]

    await number.client.put(
        "/v1/whatsapp/routing", headers=number.owner.headers, json={"closedLeadRule": "reopen"}
    )
    await number.sql(
        "UPDATE leads SET stage = 'lost', lost_category = 'price', lost_at = now() WHERE id = :i",
        i=int(second["leadId"]),
    )
    await number.customer_says("919800000040", "Third time")
    third = await number.chat(number.owner.headers, "919800000040")
    assert third["leadId"] == second["leadId"]


async def test_the_live_feed_only_carries_chats_you_may_see(
    number: Number, mailbox: Mailbox
) -> None:
    rep, rep_id = await _rep(number, mailbox, "rep@example.com")
    other, _ = await _rep(number, mailbox, "other@example.com")
    await _rotate(number, rep_id)
    start = (await number.client.get("/v1/whatsapp/events", headers=number.owner.headers)).json()[
        "cursor"
    ]
    await number.customer_says("919800000050", "hello")
    chat = await number.chat(rep, "919800000050")

    mine = (await number.client.get(f"/v1/whatsapp/events?after={start}", headers=rep)).json()
    assert mine["events"] and {e["conversationId"] for e in mine["events"]} == {chat["id"]}
    theirs = (await number.client.get(f"/v1/whatsapp/events?after={start}", headers=other)).json()
    # Nothing for someone who cannot see it, but their cursor still moves past it.
    assert theirs["events"] == [] and int(theirs["cursor"]) >= int(mine["cursor"])


async def test_usage_counts_sent_replies_and_variables_come_from_the_crm(
    number: Number, mailbox: Mailbox
) -> None:
    await number.customer_says("919800000060", "Hello")
    chat = await number.chat(number.owner.headers, "919800000060")
    values = (
        await number.client.get(
            f"/v1/whatsapp/conversations/{chat['id']}/variables", headers=number.owner.headers
        )
    ).json()
    assert values["first_name"] == "Buyer" and values["business"] == "Shop"
    assert values["agent"] == "Owner" and values["deal"] == ""

    before = (await number.client.get("/v1/whatsapp/usage", headers=number.owner.headers)).json()
    assert before == {"serviceThisMonth": 0, "templatesThisMonth": 0, "freeServicePerMonth": 1000}
    sent = await number.client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**number.owner.headers, "Idempotency-Key": "usage-1"},
        json={"kind": "text", "body": "Hi Buyer"},
    )
    assert sent.status_code == 202
    # Queued is not counted yet; once Meta accepts it, it is.
    queued = (await number.client.get("/v1/whatsapp/usage", headers=number.owner.headers)).json()
    assert queued["serviceThisMonth"] == 0
    assert await send_once(number.worker)
    after = (await number.client.get("/v1/whatsapp/usage", headers=number.owner.headers)).json()
    assert after["serviceThisMonth"] == 1
    rep, _ = await _rep(number, mailbox, "rep@example.com")
    hidden = await number.client.get(
        f"/v1/whatsapp/conversations/{chat['id']}/variables", headers=rep
    )
    assert hidden.status_code == 404
