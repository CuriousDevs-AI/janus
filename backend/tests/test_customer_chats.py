"""Customer chats, phase 1 (docs/plans/customer-chats.md): every chat has a lead and one person,
routing follows the order owner → rules → round-robin → queue, collaborators and notes stay with
the team, statuses and STOP behave, and the live feed only carries what a person may see."""

import asyncio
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

    async def webhook(self, value: dict[str, Any], field: str = "messages") -> None:
        """Any signed Meta webhook for this number, then the worker processes what it queued."""
        payload = {
            "object": "whatsapp_business_account",
            "entry": [
                {
                    "id": "987654321",
                    "changes": [
                        {
                            "field": field,
                            "value": {"metadata": {"phone_number_id": "123456789"}, **value},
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
        while await ingest_once(self.worker):
            pass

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


PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01"
    b"\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


async def test_media_quotes_reactions_and_phone_echoes(
    number: Number, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from janus_api.core import blobstore
    from janus_api.whatsapp.worker import fetch_media_once

    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    photo = b"fake-jpeg-bytes"

    async def fake_download(media_id: str, token: str) -> tuple[bytes, str, str | None]:
        assert media_id == "media-1"
        return photo, "image/jpeg", None

    uploads: list[tuple[str, int]] = []

    async def fake_upload(phone_id: str, token: str, data: bytes, mime: str, name: str) -> str:
        uploads.append((mime, len(data)))
        return "meta-media-9"

    monkeypatch.setattr(meta, "download_media", fake_download)
    monkeypatch.setattr(meta, "upload_media", fake_upload)
    owner = number.owner.headers

    # A photo from the customer: shown at once, then stored by the media lane.
    await number.webhook(
        {
            "contacts": [{"wa_id": "919800000070", "profile": {"name": "Buyer"}}],
            "messages": [
                {
                    "id": "wamid.photo",
                    "from": "919800000070",
                    "timestamp": str(int(time())),
                    "type": "image",
                    "image": {
                        "id": "media-1",
                        "mime_type": "image/jpeg",
                        "sha256": hashlib.sha256(photo).hexdigest(),
                        "caption": "This model",
                    },
                }
            ],
        }
    )
    chat = await number.chat(owner, "919800000070")
    assert chat["lastMessageBody"] == "📷 Photo: This model"
    first = (await number.timeline(owner, chat["id"]))[0]
    assert first["media"]["status"] == "pending" and first["body"] == "This model"
    assert await fetch_media_once(number.worker)
    first = (await number.timeline(owner, chat["id"]))[0]
    assert first["media"]["status"] == "stored" and first["media"]["kind"] == "image"
    got = await number.client.get(f"/v1/whatsapp/media/{first['media']['id']}", headers=owner)
    assert got.status_code == 200 and got.content == photo
    assert got.headers["content-type"] == "image/jpeg"

    # Sending a picture back, quoting theirs: uploaded to Meta by the worker, not by the request.
    uploaded = await number.client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/media",
        headers=owner,
        files={"file": ("dot.png", PNG, "image/png")},
    )
    assert uploaded.status_code == 201, uploaded.text
    bad = await number.client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/media",
        headers=owner,
        files={"file": ("run.exe", b"MZ", "application/x-msdownload")},
    )
    assert bad.json()["error"]["code"] == "media_type_unsupported"
    sent = await number.client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner, "Idempotency-Key": "photo-back"},
        json={
            "kind": "image",
            "body": "Available in blue",
            "mediaId": uploaded.json()["id"],
            "replyToId": first["id"],
        },
    )
    assert sent.status_code == 202, sent.text
    assert await send_once(number.worker)
    assert uploads == [("image/png", len(PNG))]
    out = number.sent[-1]
    assert out["image"] == {"id": "meta-media-9", "caption": "Available in blue"}
    assert out["context"] == {"message_id": "wamid.photo"}
    reply = (await number.timeline(owner, chat["id"]))[-1]
    assert reply["replyTo"]["id"] == first["id"] and reply["media"]["kind"] == "image"
    # Answering stopped the customer's wait.
    assert (await number.chat(owner, "919800000070"))["awaitingSince"] is None

    # The customer reacts to our picture and quotes it.
    our_id = "wamid.out-1"
    await number.webhook(
        {
            "messages": [
                {
                    "id": "wamid.react",
                    "from": "919800000070",
                    "timestamp": str(int(time())),
                    "type": "reaction",
                    "reaction": {"message_id": our_id, "emoji": "👍"},
                },
                {
                    "id": "wamid.quote",
                    "from": "919800000070",
                    "timestamp": str(int(time())),
                    "type": "text",
                    "text": {"body": "Price?"},
                    "context": {"from": "91", "id": our_id},
                },
            ]
        }
    )
    rows = await number.timeline(owner, chat["id"])
    assert next(r for r in rows if r["id"] == reply["id"])["reactions"] == {"customer": "👍"}
    assert rows[-1]["body"] == "Price?" and rows[-1]["replyTo"]["id"] == reply["id"]
    # We react back; it goes to WhatsApp and shows on their message.
    reacted = await number.client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages/{rows[-1]['id']}/react",
        headers=owner,
        json={"emoji": "🙏"},
    )
    assert reacted.json()["reactions"] == {"team": "🙏"}
    assert await send_once(number.worker)
    assert number.sent[-1]["reaction"] == {"message_id": "wamid.quote", "emoji": "🙏"}

    # Typed in the WhatsApp Business app on the same number: shown as ours, never resent.
    await number.webhook(
        {
            "message_echoes": [
                {
                    "id": "wamid.echo",
                    "from": "123",
                    "to": "919800000070",
                    "timestamp": str(int(time())),
                    "type": "text",
                    "text": {"body": "Sent from my phone"},
                }
            ]
        },
        field="smb_message_echoes",
    )
    echo = (await number.timeline(owner, chat["id"]))[-1]
    assert echo["source"] == "phone" and echo["direction"] == "outbound"
    assert echo["body"] == "Sent from my phone" and echo["status"] == "sent"
    assert not await send_once(number.worker)


async def test_slow_down_backs_off_and_failures_can_be_retried(
    number: Number, monkeypatch: pytest.MonkeyPatch
) -> None:
    from janus_api.core.errors import ApiError

    original = meta.request
    answers = ["slow", "ok", "rejected", "ok"]

    async def flaky(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        if path.endswith("/messages"):
            answer = answers.pop(0)
            if answer == "slow":
                raise ApiError("meta_130429", "Rate limit", 422)
            if answer == "rejected":
                raise ApiError("meta_131026", "Undeliverable", 422)
        return await original(method, path, token, **kwargs)

    monkeypatch.setattr(meta, "request", flaky)
    owner = number.owner.headers
    await number.customer_says("919800000080", "hi")
    chat = await number.chat(owner, "919800000080")
    path = f"/v1/whatsapp/conversations/{chat['id']}/messages"
    await number.client.post(
        path, headers={**owner, "Idempotency-Key": "b1"}, json={"kind": "text", "body": "One"}
    )
    assert await send_once(number.worker)
    row = (await number.timeline(owner, chat["id"]))[-1]
    assert row["status"] == "queued"  # Meta said slow down: waits, not failed.
    assert not await send_once(number.worker)
    await number.sql(
        "UPDATE whatsapp_messages SET retry_at = now() WHERE id = :i", i=int(row["id"])
    )
    assert await send_once(number.worker)
    assert (await number.timeline(owner, chat["id"]))[-1]["status"] == "accepted"

    await number.client.post(
        path, headers={**owner, "Idempotency-Key": "b2"}, json={"kind": "text", "body": "Two"}
    )
    assert await send_once(number.worker)
    failed = (await number.timeline(owner, chat["id"]))[-1]
    assert failed["status"] == "failed" and failed["errorCode"] == "meta_131026"
    again = await number.client.post(f"{path}/{failed['id']}/retry", headers=owner)
    assert again.status_code == 202 and again.json()["status"] == "queued"
    twice = await number.client.post(f"{path}/{failed['id']}/retry", headers=owner)
    assert twice.json()["id"] == again.json()["id"]  # one retry per failure, however many clicks
    assert await send_once(number.worker)
    assert (await number.timeline(owner, chat["id"]))[-1]["status"] == "accepted"


async def test_overdue_replies_alert_once_and_silence_reassigns(
    number: Number, mailbox: Mailbox
) -> None:
    from janus_api.whatsapp.worker import reassign_once, sla_alert_once

    neha, neha_id = await _rep(number, mailbox, "neha@example.com")
    amit, amit_id = await _rep(number, mailbox, "amit@example.com")
    await _rotate(number, neha_id, amit_id)
    saved = await number.client.put(
        "/v1/whatsapp/routing",
        headers=number.owner.headers,
        json={"slaFirstMinutes": 5, "reassignMinutes": 15},
    )
    assert saved.json()["slaFirstMinutes"] == 5 and saved.json()["reassignMinutes"] == 15
    await number.customer_says("919800000090", "Need 200 units")
    chat = await number.chat(number.owner.headers, "919800000090")
    first = chat["assignedUserId"]
    assert first in (str(neha_id), str(amit_id)) and chat["slaDueAt"] and chat["awaitingSince"]
    assert not await sla_alert_once(number.worker) and not await reassign_once(number.worker)

    await number.sql(
        "UPDATE whatsapp_conversations SET awaiting_since = now() - interval '20 minutes', "
        "sla_due_at = now() - interval '15 minutes' WHERE id = :i",
        i=int(chat["id"]),
    )
    views = (await number.client.get("/v1/whatsapp/views", headers=number.owner.headers)).json()
    assert views["overdue"] == 1
    assert await sla_alert_once(number.worker)
    assert not await sla_alert_once(number.worker)  # once per wait
    assert await reassign_once(number.worker)
    moved = await number.chat(number.owner.headers, "919800000090")
    assert moved["assignedUserId"] not in (None, first)
    events = [m for m in await number.timeline(number.owner.headers, chat["id"]) if m["event"]]
    assert [e["event"] for e in events][-3:] == ["sla_breached", "reassigned", "assigned"]
    assert not await reassign_once(number.worker)  # the new person gets their own 15 minutes

    # Their answer stops every timer.
    replier = neha if moved["assignedUserId"] == str(neha_id) else amit
    await number.client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**replier, "Idempotency-Key": "answer"},
        json={"kind": "text", "body": "On it"},
    )
    done = await number.chat(number.owner.headers, "919800000090")
    assert done["awaitingSince"] is None and done["slaDueAt"] is None


async def test_with_phone_hidden_the_inbox_reads_the_customer_as_their_lead_does(
    number: Number, mailbox: Mailbox
) -> None:
    """Someone whose role hides Phone reads a chat as they read its lead: no number in the chat
    list, the chat, its messages, notes, reply values, the bell or the test-run picker, and no
    search by it; they can still reply. The Owner reads it all."""
    client, owner = number.client, number.owner
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    manager_id = int((await client.get("/v1/me", headers=manager)).json()["user"]["id"])
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "manager")
    hidden = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"phone": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text
    await number.customer_says("919811177723", "Call me on 98111 77723")
    chat = await number.chat(owner.headers, "919811177723")
    chat_id = chat["id"]
    given = await client.patch(
        f"/v1/whatsapp/conversations/{chat_id}/assign",
        headers=owner.headers,
        json={"userId": str(manager_id)},
    )
    assert given.status_code == 200, given.text
    note = await client.post(
        f"/v1/whatsapp/conversations/{chat_id}/notes",
        headers=owner.headers,
        json={"body": "Their office line is 98111 77799"},
    )
    assert note.status_code == 201, note.text
    lead = (await client.get(f"/v1/leads/{chat['leadId']}", headers=manager)).json()
    assert lead.get("phone") is None, lead

    async def reads(headers: dict[str, str]) -> list[Any]:
        base = f"/v1/whatsapp/conversations/{chat_id}"
        got = [
            await client.get("/v1/whatsapp/conversations", headers=headers),
            await client.get(base, headers=headers),
            await client.get(f"{base}/messages", headers=headers),
            await client.get(f"{base}/notes", headers=headers),
            await client.get(f"{base}/variables", headers=headers),
            await client.get("/v1/notifications/unread", headers=headers),
            await client.get(
                "/v1/business/automation-records", headers=headers, params={"type": "chat"}
            ),
        ]
        for answer in got:
            assert answer.status_code == 200, (answer.url, answer.text)
        return [answer.json() for answer in got]

    listed, one, timeline, notes, values, bell, picker = await reads(manager)
    assert [c["id"] for c in listed] == [chat_id]
    assert one["phone"] is None and "phone" not in values
    assert one["lastMessageBody"] == "Call me on (phone hidden)"
    assert [m["body"] for m in timeline if m["direction"] == "inbound"] == [
        "Call me on (phone hidden)"
    ]
    assert [n["body"] for n in notes] == ["Their office line is (phone hidden)"]
    assert [r["preview"] for r in bell["replies"]] == ["Call me on (phone hidden)"]
    assert [p["id"] for p in picker] == [chat_id]
    seen = str([listed, one, timeline, notes, values, bell, picker])
    assert "98111" not in seen and "9811177723" not in seen, seen
    # Not found by a number they cannot see, in the inbox or the picker.
    for path, params in (
        ("/v1/whatsapp/conversations", {"q": "98111"}),
        ("/v1/business/automation-records", {"type": "chat", "q": "98111"}),
    ):
        found = await client.get(path, headers=manager, params=params)
        assert found.status_code == 200 and found.json() == [], found.text
    # The chat still works for them: a reply goes by the chat, not the number.
    sent = await client.post(
        f"/v1/whatsapp/conversations/{chat_id}/messages",
        headers={**manager, "Idempotency-Key": "reply-137"},
        json={"kind": "text", "body": "Calling you now"},
    )
    assert sent.status_code == 202, sent.text
    assert await send_once(number.worker)
    assert number.sent[-1]["to"] == "919811177723"

    listed, one, timeline, notes, values, bell, picker = await reads(owner.headers)
    assert one["phone"] == "+919811177723" and values["phone"] == "+919811177723"
    assert [m["body"] for m in timeline if m["direction"] == "inbound"] == [
        "Call me on 98111 77723"
    ]
    assert [n["body"] for n in notes] == ["Their office line is 98111 77799"]
    found = await client.get(
        "/v1/whatsapp/conversations", headers=owner.headers, params={"q": "98111"}
    )
    assert [c["id"] for c in found.json()] == [chat_id]


async def test_with_phone_hidden_chat_pushes_read_as_the_bell_does(
    number: Number, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Browser notifications about a chat are read by each recipient's own field access, as the
    bell is: no number for someone whose role hides Phone, the text as written for the Owner."""
    from janus_api.push import service as push
    from janus_api.whatsapp import routing

    pushed: list[tuple[int, dict[str, str]]] = []

    async def fake_send(
        db: AsyncSession, user_id: int, tenant_ids: list[int], message: dict[str, str]
    ) -> int:
        pushed.append((user_id, message))
        return 1

    monkeypatch.setattr(push, "_private_key", lambda: object())
    monkeypatch.setattr(push, "send_to_user", fake_send)

    async def pushes() -> list[tuple[int, dict[str, str]]]:
        await asyncio.gather(*routing._tasks)
        got = pushed[:]
        pushed.clear()
        return got

    client, owner = number.client, number.owner
    owner_id = int((await client.get("/v1/me", headers=owner.headers)).json()["user"]["id"])
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    manager_id = int((await client.get("/v1/me", headers=manager)).json()["user"]["id"])
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "manager")
    hidden = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"phone": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text
    await number.customer_says("919811177723", "Call me on 98111 77723")
    chat_id = (await number.chat(owner.headers, "919811177723"))["id"]
    base = f"/v1/whatsapp/conversations/{chat_id}"
    # The Owner, given the new chat, reads it as written.
    assert [(u, m["title"], m["body"], m["url"]) for u, m in await pushes()] == [
        (owner_id, "New chat for you", "Call me on 98111 77723", f"/inbox?c={chat_id}")
    ]

    given = await client.patch(
        f"{base}/assign", headers=owner.headers, json={"userId": str(manager_id)}
    )
    assert given.status_code == 200, given.text
    assert [(u, m["title"], m["body"]) for u, m in await pushes()] == [
        (manager_id, "New chat for you", "Call me on (phone hidden)")
    ]
    # A customer with no name is named by their number in the title.
    await number.sql("UPDATE contacts SET name = '' WHERE phone_e164 = '+919811177723'")
    await number.customer_says("919811177723", "Still waiting, ring 98111 77723")
    assert [(u, m["title"], m["body"]) for u, m in await pushes()] == [
        (manager_id, "(phone hidden)", "Still waiting, ring (phone hidden)")
    ]
    # A note naming them, long enough that the number falls where the push is cut.
    note = await client.post(
        f"{base}/notes",
        headers=owner.headers,
        json={"body": "Note " * 39 + "98111 77799 is the office", "mentions": [str(manager_id)]},
    )
    assert note.status_code == 201, note.text
    [(user_id, message)] = await pushes()
    assert user_id == manager_id and message["title"].endswith("mentioned you")
    assert message["body"] == ("Note " * 39 + "(phone hidden) is the office")[:200]


async def test_a_reply_with_hidden_value_markers_is_not_sent(
    number: Number, mailbox: Mailbox
) -> None:
    """A reply carrying what a field hidden from its sender reads as (a suggested reply written
    from the chat as they read it) is refused before it reaches the customer; someone with
    nothing hidden sends the same words."""
    client, owner = number.client, number.owner
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "manager")
    hidden = await client.put(
        f"/v1/field-access/{role}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden"}},
    )
    assert hidden.status_code == 200, hidden.text
    await number.customer_says("919811177723", "Call me on 98111 77723 about Rs 45,000")
    chat_id = (await number.chat(owner.headers, "919811177723"))["id"]
    manager_id = (await client.get("/v1/me", headers=manager)).json()["user"]["id"]
    given = await client.patch(
        f"/v1/whatsapp/conversations/{chat_id}/assign",
        headers=owner.headers,
        json={"userId": manager_id},
    )
    assert given.status_code == 200, given.text
    url = f"/v1/whatsapp/conversations/{chat_id}/messages"

    for i, body in enumerate(
        ["Sure, we will call you on (phone hidden) today", "Yes, ₹ (hidden) is the price"]
    ):
        refused = await client.post(
            url,
            headers={**manager, "Idempotency-Key": f"markers-{i}"},
            json={"kind": "text", "body": body},
        )
        assert refused.status_code == 422, refused.text
        error = refused.json()["error"]
        assert error["code"] == "text_has_hidden_values"
        assert (
            error["message"] == "Message: this text contains hidden values. Type it without them."
        )
    assert not await send_once(number.worker)
    timeline = await number.timeline(owner.headers, chat_id)
    assert [m["direction"] for m in timeline if m["direction"] != "system"] == ["inbound"]

    # Their own words are sent; so are the same words from the Owner, who has nothing hidden.
    for headers, key, body in (
        (manager, "own-words", "Calling you now"),
        (owner.headers, "owner-words", "Sure, we will call you on (phone hidden) today"),
    ):
        sent = await client.post(
            url,
            headers={**headers, "Idempotency-Key": key},
            json={"kind": "text", "body": body},
        )
        assert sent.status_code == 202, sent.text
        assert await send_once(number.worker)
