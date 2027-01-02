"""Each person's own notification preferences: per kind, in the bell, in the browser, by email.
Saved per person, private to them, and respected by the bell and the worker."""

from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.crm import notifications
from janus_api.push import service as push
from tests.conftest import Mailbox
from tests.test_crm_phase2_leads import _from_source
from tests.test_notifications import _events, _team, worker  # noqa: F401  (fixture)

URL = "/v1/notifications/preferences"


def _by_kind(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["kind"]: item for item in body["items"]}


async def _fake_push(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, dict[str, str]]]:
    sent: list[tuple[int, dict[str, str]]] = []

    async def fake_send(
        db: AsyncSession, user_id: int, tenant_ids: list[int], message: dict[str, str]
    ) -> int:
        sent.append((user_id, message))
        return 1

    monkeypatch.setattr(push, "_private_key", lambda: object())
    monkeypatch.setattr(push, "send_to_user", fake_send)
    return sent


async def test_defaults_apply_until_you_save(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    from tests.helpers import signup

    owner = await signup(client, mailbox)
    got = await client.get(URL, headers=owner.headers)
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["saved"] is False
    prefs = _by_kind(body)
    assert list(prefs) == [
        "lead_assigned",
        "quote_viewed",
        "quote_accepted",
        "quote_declined",
        "customer_waiting",
        "automation",
        "workflow_approval",
        "email_engaged",
        "booking",
        "tasks_withdrawn",
        "task_assigned",
        "request_decided",
        "support_ticket",
    ]
    assert all(p["inApp"] for p in prefs.values())
    assert prefs["lead_assigned"]["push"] and prefs["customer_waiting"]["push"]
    assert not prefs["quote_viewed"]["push"] and not prefs["quote_accepted"]["push"]
    assert all(p["email"] is False for k, p in prefs.items() if k != "customer_waiting")
    # A customer waiting for a reply is told from the chat itself: no email is offered.
    assert prefs["customer_waiting"]["email"] is None
    assert (await client.get(URL)).status_code == 401


async def test_preferences_are_saved_per_person_and_private(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    saved = await client.put(
        URL,
        headers=rep,
        json={
            "items": [
                {"kind": "lead_assigned", "inApp": True, "push": False, "email": True},
                {"kind": "customer_waiting", "inApp": False, "push": False, "email": True},
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    mine = _by_kind((await client.get(URL, headers=rep)).json())
    lead = mine["lead_assigned"]
    assert (lead["inApp"], lead["push"], lead["email"]) == (True, False, True)
    assert sorted(lead["ownChoice"]) == ["email", "inApp", "push"]
    # Email stays not offered where it is not; kinds left out keep their defaults.
    assert mine["customer_waiting"]["inApp"] is False and mine["customer_waiting"]["email"] is None
    assert mine["quote_accepted"]["inApp"] is True
    # The owner's own choices are untouched: still the defaults.
    theirs = (await client.get(URL, headers=owner.headers)).json()
    assert theirs["saved"] is False and _by_kind(theirs)["lead_assigned"]["push"] is True

    bad = await client.put(
        URL, headers=rep, json={"items": [{"kind": "everything", "inApp": False, "push": False}]}
    )
    assert bad.status_code == 422

    # The database keeps the row to its person: not the owner, not another company's context.
    async with admin_engine.connect() as db:
        await db.execute(text("SET ROLE janus_app"))
        await db.execute(
            text("SELECT set_config('app.tenant_id', :t, false)"), {"t": str(owner.tenant_id)}
        )
        for user, seen in ((owner.user_id, 0), (rep_id, 1)):
            await db.execute(text("SELECT set_config('app.user_id', :u, false)"), {"u": str(user)})
            assert await db.scalar(text("SELECT count(*) FROM user_notification_prefs")) == seen
        await db.execute(
            text("SELECT set_config('app.user_id', :u, false)"), {"u": str(owner.user_id)}
        )
        changed = await db.execute(text("UPDATE user_notification_prefs SET prefs = '{}'"))
        assert changed.rowcount == 0
        await db.rollback()


async def test_the_worker_skips_push_when_off_and_emails_when_on(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    await client.put(
        URL,
        headers=rep,
        json={"items": [{"kind": "lead_assigned", "inApp": True, "push": False, "email": True}]},
    )
    sent = await _fake_push(monkeypatch)
    before = len(mailbox.messages)
    await _from_source(owner.tenant_id, "9000002101", owner_id=rep_id)
    assert await notifications.push_once(worker) is True
    assert await notifications.push_once(worker) is False
    assert sent == []
    mails = mailbox.messages[before:]
    assert len(mails) == 1
    assert mails[0][0] == "rep@example.com"
    assert mails[0][1] == "New lead for you: Caller 9000002101"
    assert "/leads/" in mails[0][2] and "My account" in mails[0][2]
    # Still in the bell: only the browser notification was switched off.
    assert len(await _events(client, rep)) == 1


async def test_with_no_row_the_worker_pushes_by_default_and_sends_no_email(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    sent = await _fake_push(monkeypatch)
    before = len(mailbox.messages)
    await _from_source(owner.tenant_id, "9000002201", owner_id=rep_id)
    assert await notifications.push_once(worker) is True
    assert [user for user, _ in sent] == [rep_id]
    assert mailbox.messages[before:] == []


async def test_the_bell_leaves_out_what_you_switched_off_for_it(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    await _from_source(owner.tenant_id, "9000002301", owner_id=rep_id)
    assert len(await _events(client, rep)) == 1
    assert (await client.get("/v1/notifications/unread", headers=rep)).json()["unreadEvents"] == 1
    await client.put(
        URL,
        headers=rep,
        json={"items": [{"kind": "lead_assigned", "inApp": False, "push": True}]},
    )
    assert await _events(client, rep) == []
    assert (await client.get("/v1/notifications/unread", headers=rep)).json()["unreadEvents"] == 0
    # Switched back on: it was kept, so it shows again.
    await client.put(
        URL,
        headers=rep,
        json={"items": [{"kind": "lead_assigned", "inApp": True, "push": True}]},
    )
    assert len(await _events(client, rep)) == 1
