"""Notifications for CRM & Sales: a lead given to you, your quote opened or answered by the
customer, chats waiting for your reply, and what needs you. Each person sees only their own."""

import os
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.crm import notifications
from janus_api.push import service as push
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_crm_field_access import _role_id
from tests.test_crm_phase2_leads import _from_source
from tests.test_crm_quotes import _deal, _item, _quote, _send_manual


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _team(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> tuple[Account, dict[str, str], int]:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    async with admin_engine.connect() as db:
        rep_id = await db.scalar(text("SELECT id FROM users WHERE email = 'rep@example.com'"))
    return owner, rep, int(rep_id)


async def _events(client: httpx.AsyncClient, who: dict[str, str]) -> list[dict[str, Any]]:
    page = await client.get("/v1/notifications", headers=who)
    assert page.status_code == 200, page.text
    return list(page.json()["items"])


async def test_a_lead_assigned_by_someone_else_tells_its_new_owner_only(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "n-1"},
        json={"name": "Priya Sharma", "phone": "9000001101"},
    )
    assert made.status_code in (200, 201), made.text
    lead_id = made.json()["id"]
    # Typing in your own lead is not news to you.
    assert await _events(client, owner.headers) == []

    given = await client.post(
        "/v1/leads/assign",
        headers=owner.headers,
        json={"leadIds": [lead_id], "ownerId": str(rep_id)},
    )
    assert given.status_code == 200, given.text
    events = await _events(client, rep)
    assert len(events) == 1
    assert events[0]["kind"] == "lead_assigned" and not events[0]["read"]
    assert events[0]["title"] == "Owner assigned you the lead Priya Sharma"
    assert events[0]["link"] == f"/leads/{lead_id}?workspace=crm-sales"
    # Giving it to the same person again says nothing new.
    await client.post(
        "/v1/leads/assign",
        headers=owner.headers,
        json={"leadIds": [lead_id], "ownerId": str(rep_id)},
    )
    assert len(await _events(client, rep)) == 1
    # Nobody else sees it: not the owner who assigned it, not through the API, not in the table.
    assert await _events(client, owner.headers) == []
    assert (
        await client.post(f"/v1/notifications/{events[0]['id']}/read", headers=owner.headers)
    ).status_code == 404

    summary = (await client.get("/v1/notifications/unread", headers=rep)).json()
    assert summary["unreadEvents"] == 1 and summary["total"] >= 1
    read = await client.post(f"/v1/notifications/{events[0]['id']}/read", headers=rep)
    assert read.status_code == 204
    assert (await _events(client, rep))[0]["read"] is True
    assert (await client.get("/v1/notifications/unread", headers=rep)).json()["unreadEvents"] == 0


async def test_a_lead_from_a_source_tells_whoever_gets_it(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    lead_id = await _from_source(owner.tenant_id, "9000001201", owner_id=rep_id)
    events = await _events(client, rep)
    assert [e["title"] for e in events] == ["New lead for you: Caller 9000001201"]
    assert events[0]["body"].startswith("From Webhook")
    assert events[0]["link"] == f"/leads/{lead_id}?workspace=crm-sales"
    # A lead nobody owns tells nobody.
    await _from_source(owner.tenant_id, "9000001202")
    assert len(await _events(client, rep)) == 1
    assert await _events(client, owner.headers) == []


async def test_the_customer_opening_and_accepting_a_quote_tells_its_owner(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, _ = await _team(client, mailbox, admin_engine)
    deal_id = await _deal(client, owner.headers, "note-1")
    await _item(client, owner.headers, deal_id)
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    token = await _send_manual(client, owner.headers, quote["id"])
    base = f"/v1/public/quotes/{token}"
    assert (await client.get(base)).status_code == 200
    assert (await client.get(base)).status_code == 200  # the same visit counts once
    accepted = await client.post(
        f"{base}/accept", json={"name": "Ravi Kumar", "agree": True, "version": 1}
    )
    assert accepted.status_code == 200, accepted.text

    events = await _events(client, owner.headers)
    assert [e["kind"] for e in events] == ["quote_accepted", "quote_viewed"]
    assert events[0]["title"].endswith(f"accepted quote {quote['number']}")
    assert events[0]["body"] == "Accepted online by Ravi Kumar."
    assert events[1]["title"].endswith(f"opened quote {quote['number']}")
    assert all(e["link"] == f"/quotes/{quote['id']}?workspace=crm-sales" for e in events)
    assert await _events(client, rep) == []

    done = await client.post("/v1/notifications/read-all", headers=owner.headers)
    assert done.status_code == 204
    assert all(e["read"] for e in await _events(client, owner.headers))


async def test_the_database_keeps_each_persons_notifications_to_them(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    await _from_source(owner.tenant_id, "9000001301", owner_id=rep_id)
    async with admin_engine.connect() as db:
        await db.execute(text("SET ROLE janus_app"))
        await db.execute(
            text("SELECT set_config('app.tenant_id', :t, false)"), {"t": str(owner.tenant_id)}
        )
        for user, seen in ((owner.user_id, 0), (rep_id, 1)):
            await db.execute(text("SELECT set_config('app.user_id', :u, false)"), {"u": str(user)})
            assert await db.scalar(text("SELECT count(*) FROM notification_events")) == seen
        # The owner cannot mark the rep's notification read, either.
        await db.execute(
            text("SELECT set_config('app.user_id', :u, false)"), {"u": str(owner.user_id)}
        )
        changed = await db.execute(text("UPDATE notification_events SET read_at = now()"))
        assert changed.rowcount == 0
        await db.rollback()


async def test_the_worker_sends_each_new_notification_to_the_browser_once(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    await _from_source(owner.tenant_id, "9000001401", owner_id=rep_id)
    sent: list[tuple[int, dict[str, str]]] = []

    async def fake_send(
        db: AsyncSession, user_id: int, tenant_ids: list[int], message: dict[str, str]
    ) -> int:
        sent.append((user_id, message))
        raise RuntimeError("push service down")  # a failure must not bring it back

    monkeypatch.setattr(push, "_private_key", lambda: object())
    monkeypatch.setattr(push, "send_to_user", fake_send)
    assert await notifications.push_once(worker) is True
    assert await notifications.push_once(worker) is False
    assert len(sent) == 1 and sent[0][0] == rep_id
    assert sent[0][1]["title"] == "New lead for you: Caller 9000001401"
    assert sent[0][1]["url"].startswith("/leads/")
    async with admin_engine.connect() as db:
        assert (
            await db.scalar(
                text("SELECT count(*) FROM notification_events WHERE pushed_at IS NULL")
            )
            == 0
        )


async def test_the_bell_needs_crm_access(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    assert (await client.get("/v1/notifications", headers=owner.headers)).status_code == 200
    summary = await client.get("/v1/notifications/unread", headers=owner.headers)
    assert summary.status_code == 200, summary.text
    assert set(summary.json()) >= {"unreadEvents", "waitingReplies", "needsYou", "total"}
    assert (await client.get("/v1/notifications")).status_code == 401


async def test_a_customer_waiting_for_your_reply_shows_in_your_bell(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    lead_id = await _from_source(owner.tenant_id, "9000001501", owner_id=rep_id)
    async with admin_engine.begin() as db:
        chat = await db.scalar(
            text(
                "INSERT INTO whatsapp_conversations (tenant_id, connection_id, contact_id, lead_id,"
                " last_message_body, last_inbound_at, awaiting_since)"
                " SELECT l.tenant_id, r.connection_id, l.contact_id, l.id, 'Is it in stock?',"
                " now(), now() FROM leads l JOIN ingest_receipts r ON r.id = l.receipt_id"
                " WHERE l.id = :l RETURNING id"
            ),
            {"l": lead_id},
        )
    mine = (await client.get("/v1/notifications/unread", headers=rep)).json()
    assert mine["waitingReplies"] == 1
    assert mine["replies"][0]["customer"] == "Caller 9000001501"
    assert mine["replies"][0]["preview"] == "Is it in stock?"
    assert mine["replies"][0]["link"] == f"/inbox?c={chat}&workspace=crm-sales"
    theirs = (await client.get("/v1/notifications/unread", headers=owner.headers)).json()
    assert theirs["waitingReplies"] == 0
    # Answered: the customer is no longer waiting.
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE whatsapp_conversations SET awaiting_since = NULL"))
    assert (await client.get("/v1/notifications/unread", headers=rep)).json()["waitingReplies"] == 0


async def test_notification_text_follows_the_recipients_field_access(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bell, the browser and the email read a notification's text as its recipient may see
    it when it is read, not when it was written; links and ids stay as they are."""
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    lead_id = await _from_source(owner.tenant_id, "9000001601", owner_id=rep_id)
    owners_lead = await _from_source(owner.tenant_id, "9000001602", owner_id=owner.user_id)
    lead = (await client.get(f"/v1/leads/{lead_id}", headers=owner.headers)).json()
    task = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "call",
            "subject": "Collect PO (₹2,40,000) call 98111 77702",
            "leadId": str(lead_id),
            "contactId": lead["customerId"],
            "dueAt": "2026-12-12T05:30:00Z",
            "assignedTo": str(rep_id),
        },
    )
    assert task.status_code == 201, task.text
    for who in (rep, owner.headers):
        put = await client.put(
            "/v1/notifications/preferences",
            headers=who,
            json={
                "items": [{"kind": k, "email": True} for k in ("task_assigned", "lead_assigned")]
            },
        )
        assert put.status_code == 200, put.text
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO whatsapp_conversations (tenant_id, connection_id, contact_id, lead_id,"
                " last_message_body, last_inbound_at, awaiting_since)"
                " SELECT l.tenant_id, r.connection_id, l.contact_id, l.id, 'Call me on 9876543210',"
                " now(), now() FROM leads l JOIN ingest_receipts r ON r.id = l.receipt_id"
                " WHERE l.id = :l"
            ),
            {"l": lead_id},
        )
    as_written = await _events(client, rep)
    assert [e["title"] for e in as_written] == [
        "Owner gave you a task: Collect PO (₹2,40,000) call 98111 77702",
        "New lead for you: Caller 9000001601",
    ]
    # Hidden after the events were written: they read hidden all the same.
    hide = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'agent')}",
        headers=owner.headers,
        json={"fields": {"amount": "hidden", "phone": "hidden", "email": "hidden"}},
    )
    assert hide.status_code == 200, hide.text

    shown = await _events(client, rep)
    assert [e["title"] for e in shown] == [
        "Owner gave you a task: Collect PO (₹ (hidden)) call (phone hidden)",
        "New lead for you: Caller (phone hidden)",
    ]
    keep = ("id", "kind", "link", "createdAt", "read")
    assert [{k: e[k] for k in keep} for e in shown] == [{k: e[k] for k in keep} for e in as_written]
    assert [e["title"] for e in await _events(client, owner.headers)] == [
        "New lead for you: Caller 9000001602"
    ]
    # The customer's chat reads as the inbox shows it, through their field access.
    summary = (await client.get("/v1/notifications/unread", headers=rep)).json()
    assert summary["replies"][0]["preview"] == "Call me on (phone hidden)"
    chat_id = summary["replies"][0]["conversationId"]
    chat = (await client.get(f"/v1/whatsapp/conversations/{chat_id}", headers=rep)).json()
    assert chat["lastMessageBody"] == summary["replies"][0]["preview"]

    sent: list[tuple[int, dict[str, str]]] = []

    async def fake_send(
        db: AsyncSession, user_id: int, tenant_ids: list[int], message: dict[str, str]
    ) -> int:
        sent.append((user_id, message))
        return 1

    monkeypatch.setattr(push, "_private_key", lambda: object())
    monkeypatch.setattr(push, "send_to_user", fake_send)
    while await notifications.push_once(worker):
        pass
    pushed = {(user, m["title"], m["url"]) for user, m in sent}
    assert pushed == {
        (rep_id, shown[0]["title"], shown[0]["link"]),
        (rep_id, shown[1]["title"], shown[1]["link"]),
        (
            owner.user_id,
            "New lead for you: Caller 9000001602",
            f"/leads/{owners_lead}?workspace=crm-sales",
        ),
    }
    emails = {(to, subject) for to, subject, body in mailbox.messages if "Open it in Janus" in body}
    assert emails == {
        ("rep@example.com", shown[0]["title"]),
        ("rep@example.com", shown[1]["title"]),
        (owner.email, "New lead for you: Caller 9000001602"),
    }
    texts = [body for to, _, body in mailbox.messages if to == "rep@example.com"]
    assert not any("98111" in body or "2,40,000" in body for body in texts)
    assert any(f"/activities?open={task.json()['id']}&workspace=crm-sales" in b for b in texts)


async def test_with_owner_hidden_the_bell_does_not_name_who_gave_you_work(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With Owner hidden the task itself hides who made it, so its notice does not name them
    either: not in the bell, the browser or the email. The rest of the text and the links stay."""
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "n-131"},
        json={"name": "Priya Sharma", "phone": "9000001131"},
    )
    assert lead.status_code in (200, 201), lead.text
    lead_id = lead.json()["id"]
    given = await client.post(
        "/v1/leads/assign",
        headers=owner.headers,
        json={"leadIds": [lead_id], "ownerId": str(rep_id)},
    )
    assert given.status_code == 200, given.text
    task = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "task",
            "subject": "Ask Owner Mehta for the PO",
            "leadId": lead_id,
            "dueAt": "2026-12-12T05:30:00Z",
            "assignedTo": str(rep_id),
        },
    )
    assert task.status_code == 201, task.text
    for kind in ("task_assigned", "lead_assigned"):
        put = await client.put(
            "/v1/notifications/preferences",
            headers=rep,
            json={"items": [{"kind": kind, "email": True}]},
        )
        assert put.status_code == 200, put.text
    as_written = await _events(client, rep)
    assert [e["title"] for e in as_written] == [
        "Owner gave you a task: Ask Owner Mehta for the PO",
        "Owner assigned you the lead Priya Sharma",
    ]
    agent = await _role_id(client, owner.headers, "agent")
    hide = await client.put(
        f"/v1/field-access/{agent}", headers=owner.headers, json={"fields": {"owner": "hidden"}}
    )
    assert hide.status_code == 200, hide.text
    shown = await _events(client, rep)
    assert [e["title"] for e in shown] == [
        "A colleague gave you a task: Ask Owner Mehta for the PO",
        "A colleague assigned you the lead Priya Sharma",
    ]
    keep = ("id", "kind", "body", "link", "createdAt", "read")
    assert [{k: e[k] for k in keep} for e in shown] == [{k: e[k] for k in keep} for e in as_written]

    sent: list[dict[str, str]] = []

    async def fake_send(
        db: AsyncSession, user_id: int, tenant_ids: list[int], message: dict[str, str]
    ) -> int:
        sent.append(message)
        return 1

    monkeypatch.setattr(push, "_private_key", lambda: object())
    monkeypatch.setattr(push, "send_to_user", fake_send)
    while await notifications.push_once(worker):
        pass
    assert {(m["title"], m["url"]) for m in sent} == {(e["title"], e["link"]) for e in shown}
    emails = [
        (s, b) for to, s, b in mailbox.messages if to == "rep@example.com" and "Open it in" in b
    ]
    assert {s for s, _ in emails} == {e["title"] for e in shown}
    assert not any("Owner gave" in b or "Owner assigned" in b for _, b in emails)

    # Read when it is read: shown again, the names come back.
    put = await client.put(
        f"/v1/field-access/{agent}", headers=owner.headers, json={"fields": {"owner": "edit"}}
    )
    assert put.status_code == 200, put.text
    assert [e["title"] for e in await _events(client, rep)] == [e["title"] for e in as_written]
