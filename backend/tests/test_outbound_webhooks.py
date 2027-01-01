"""Outbound webhooks (Business → Developers): signed, retried with backoff, switched off after
repeated failures, never to a private address, and one company's never seen by another."""

import hashlib
import hmac
import json
import os
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.business import webhooks
from janus_api.developers import outbound
from tests.conftest import Mailbox
from tests.helpers import Account, signup

PUBLIC = "93.184.216.34"


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class Receiver:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.answers: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return httpx.Response(self.answers.pop(0) if self.answers else 200)


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch) -> Receiver:
    got = Receiver()

    async def lookup(host: str, port: int) -> list[str]:
        return {"hooks.example.com": [PUBLIC], "inside.example.com": ["10.0.0.7"]}[host]

    monkeypatch.setattr(webhooks, "TRANSPORT", httpx.MockTransport(got))
    monkeypatch.setattr(webhooks, "RESOLVE", lookup)
    return got


async def _endpoint(
    client: httpx.AsyncClient, owner: Account, events: list[str], url: str = ""
) -> dict[str, str]:
    made = await client.post(
        "/v1/developers/webhooks",
        headers=owner.headers,
        json={"url": url or "https://hooks.example.com/janus", "events": events},
    )
    assert made.status_code == 201, made.text
    assert made.json()["secret"].startswith("whsec_")
    return made.json()


async def _lead(client: httpx.AsyncClient, owner: Account, phone: str) -> dict[str, str]:
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": phone},
        json={"name": "Gupta Steels", "phone": phone, "requirement": "MS pipes"},
    )
    assert made.status_code == 201, made.text
    return made.json()


async def _due_now(admin_engine: AsyncEngine) -> None:
    async with admin_engine.begin() as connection:
        await connection.execute(
            text("UPDATE webhook_deliveries SET next_attempt_at = now() WHERE status = 'pending'")
        )


async def test_signed_delivery_and_retry_with_backoff(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    receiver: Receiver,
) -> None:
    owner = await signup(client, mailbox)
    # Never plain http, a private address, or a name for the local network.
    for url in ("http://hooks.example.com/x", "https://127.0.0.1/x", "https://localhost/x"):
        refused = await client.post(
            "/v1/developers/webhooks",
            headers=owner.headers,
            json={"url": url, "events": ["lead.created"]},
        )
        assert refused.status_code == 422, url
    endpoint = await _endpoint(client, owner, ["lead.created", "lead.updated"])
    secret = endpoint["secret"]
    listed = (await client.get("/v1/developers/webhooks", headers=owner.headers)).json()
    assert "secret" not in listed[0] and "secretEncrypted" not in listed[0]

    lead = await _lead(client, owner, "+919811144401")
    receiver.answers = [503]
    assert await outbound.deliver_once(worker)
    assert len(receiver.calls) == 1
    call = receiver.calls[0]
    body = call.content
    stamp = call.headers["X-Janus-Timestamp"]
    expected = (
        "sha256="
        + hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    )
    assert hmac.compare_digest(call.headers["X-Janus-Signature"], expected)
    assert call.headers["X-Janus-Event"] == "lead.created"
    assert call.headers["host"] == "hooks.example.com"
    payload = json.loads(body)
    assert payload["type"] == "lead.created" and payload["data"]["lead"]["id"] == lead["id"]
    assert payload["data"]["customer"]["phone"] == "+919811144401"
    assert call.headers["X-Janus-Delivery"] == payload["id"]

    # A busy receiver: kept for later, with the code it answered, not sent again straight away.
    page = (
        await client.get(
            f"/v1/developers/webhooks/{endpoint['id']}/deliveries", headers=owner.headers
        )
    ).json()
    first = page["items"][0]
    assert first["status"] == "pending" and first["attempts"] == 1
    assert first["responseCode"] == 503 and first["nextAttemptAt"]
    assert not await outbound.deliver_once(worker)
    await _due_now(admin_engine)
    assert await outbound.deliver_once(worker)
    assert len(receiver.calls) == 2
    # Every try of one event carries the same delivery id, so a receiver can drop repeats.
    assert receiver.calls[1].headers["X-Janus-Delivery"] == payload["id"]
    page = (
        await client.get(
            f"/v1/developers/webhooks/{endpoint['id']}/deliveries", headers=owner.headers
        )
    ).json()
    assert page["items"][0]["status"] == "delivered" and page["items"][0]["responseCode"] == 200

    # A final refusal (4xx) is not retried; it can be sent again by hand.
    await client.patch(
        f"/v1/leads/{lead['id']}", headers=owner.headers, json={"requirement": "GI pipes"}
    )
    receiver.answers = [410]
    assert await outbound.deliver_once(worker)
    page = (
        await client.get(
            f"/v1/developers/webhooks/{endpoint['id']}/deliveries", headers=owner.headers
        )
    ).json()
    failed = page["items"][0]
    assert failed["event"] == "lead.updated" and failed["status"] == "failed"
    assert failed["responseCode"] == 410
    again = await client.post(
        f"/v1/developers/webhooks/{endpoint['id']}/deliveries/{failed['id']}/retry",
        headers=owner.headers,
    )
    assert again.status_code == 200 and again.json()["status"] == "pending"
    assert await outbound.deliver_once(worker)
    assert len(receiver.calls) == 4

    # Events the endpoint did not choose are not sent.
    deal = await client.post(
        f"/v1/leads/{lead['id']}/deal",
        headers=owner.headers,
        json={"name": "Pipes", "amount": "90000", "stage": "won"},
    )
    assert deal.status_code == 200, deal.text
    assert not await outbound.deliver_once(worker)


async def test_test_ping_and_switch_off_after_repeated_failures(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    endpoint = await _endpoint(client, owner, ["lead.created"])
    ping = await client.post(
        f"/v1/developers/webhooks/{endpoint['id']}/test", headers=owner.headers
    )
    assert ping.status_code == 200, ping.text
    assert ping.json()["status"] == "delivered" and ping.json()["responseCode"] == 200
    assert json.loads(receiver.calls[0].content)["type"] == "ping"

    # An address that turns out to be inside a private network is never called.
    inside = await _endpoint(client, owner, ["lead.created"], "https://inside.example.com/hook")
    blocked = await client.post(
        f"/v1/developers/webhooks/{inside['id']}/test", headers=owner.headers
    )
    assert blocked.json()["status"] == "failed" and "private" in blocked.json()["error"]
    assert len(receiver.calls) == 1
    await client.delete(f"/v1/developers/webhooks/{inside['id']}", headers=owner.headers)

    monkeypatch.setattr(outbound, "DISABLE_AFTER", 3)
    for i in range(3):
        await _lead(client, owner, f"+91981115550{i}")
    receiver.answers = [500, 500, 500]
    assert await outbound.deliver_once(worker)
    listed = (await client.get("/v1/developers/webhooks", headers=owner.headers)).json()
    assert listed[0]["status"] == "disabled" and "3 failed tries" in listed[0]["disabledReason"]
    # Nothing more is sent while it is off; the person who added it is told.
    await _lead(client, owner, "+919811155509")
    await _due_now(admin_engine)
    assert not await outbound.deliver_once(worker)
    async with admin_engine.connect() as connection:
        told = await connection.scalar(
            text("SELECT count(*) FROM notification_events WHERE title LIKE 'A webhook%'")
        )
        audited = await connection.scalar(
            text("SELECT count(*) FROM audit_log WHERE action = 'webhook.disabled'")
        )
    assert told == 1 and audited == 1

    back = await client.patch(
        f"/v1/developers/webhooks/{endpoint['id']}", headers=owner.headers, json={"enabled": True}
    )
    assert back.status_code == 200 and back.json()["status"] == "active"
    assert back.json()["failureStreak"] == 0 and back.json()["disabledReason"] is None
    rotated = await client.post(
        f"/v1/developers/webhooks/{endpoint['id']}/rotate-secret", headers=owner.headers
    )
    assert rotated.json()["secret"] != endpoint["secret"]


async def test_one_company_never_sees_anothers_webhooks(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    receiver: Receiver,
) -> None:
    first = await signup(client, mailbox, "first@example.com")
    second = await signup(client, mailbox, "second@example.com")
    mine = await _endpoint(client, first, ["lead.created"])
    assert (await client.get("/v1/developers/webhooks", headers=second.headers)).json() == []
    for path in ("deliveries", "test"):
        method = client.get if path == "deliveries" else client.post
        response = await method(
            f"/v1/developers/webhooks/{mine['id']}/{path}", headers=second.headers
        )
        assert response.status_code == 404
    changed = await client.patch(
        f"/v1/developers/webhooks/{mine['id']}", headers=second.headers, json={"enabled": False}
    )
    assert changed.status_code == 404

    # The other company's new lead goes nowhere: only events of the endpoint's own company.
    await _lead(client, second, "+919811166601")
    assert not await outbound.deliver_once(worker)
    await _lead(client, first, "+919811166602")
    assert await outbound.deliver_once(worker)
    assert len(receiver.calls) == 1
    assert json.loads(receiver.calls[0].content)["data"]["customer"]["phone"] == "+919811166602"


async def test_a_refused_address_says_why_and_which_field(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """A 422 carries the validator's own sentence and the field, not a bare "Invalid request."."""
    owner = await signup(client, mailbox)
    refused = await client.post(
        "/v1/developers/webhooks",
        headers=owner.headers,
        json={"url": "http://localhost:5555", "description": "", "events": ["lead.created"]},
    )
    assert refused.status_code == 422
    error = refused.json()["error"]
    assert error["code"] == "validation_error"
    assert error["message"].startswith("Janus cannot call this address: ")
    assert error["detail"] == {"field": "url"}
    no_events = await client.post(
        "/v1/developers/webhooks",
        headers=owner.headers,
        json={"url": "https://hooks.example.com/janus", "events": []},
    )
    assert no_events.json()["error"]["message"] == "Check events."


async def test_a_field_called_body_is_named_and_broken_json_is_not(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """pydantic puts "body" first in every body error's location; a field that is itself called
    body (a note's text) is still the field to check."""
    owner = await signup(client, mailbox)
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "body-field"},
        json={"name": "Asha Traders", "phone": "9876543210", "requirement": "40 cartons"},
    )
    assert lead.status_code == 201, lead.text
    short = await client.post(
        f"/v1/leads/{lead.json()['id']}/notes", headers=owner.headers, json={"body": "x"}
    )
    assert short.status_code == 422
    assert short.json()["error"]["message"] == "Body is too short (2 characters at least)."
    assert short.json()["error"]["detail"] == {"field": "body"}
    broken = await client.post(
        "/v1/developers/webhooks",
        headers={**owner.headers, "Content-Type": "application/json"},
        content=b'{"url": ',
    )
    assert broken.status_code == 422
    assert broken.json()["error"] == {
        "code": "validation_error",
        "message": "Check what you entered and try again.",
    }


async def test_a_webhook_carries_only_what_the_person_who_added_it_may_see(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    receiver: Receiver,
) -> None:
    from tests.helpers import accept_new, invite

    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "admin")
    hidden = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"phone": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text
    made = await client.post(
        "/v1/developers/webhooks",
        headers=admin,
        json={"url": "https://hooks.example.com/admin", "events": ["lead.created"]},
    )
    assert made.status_code == 201, made.text
    await _endpoint(client, owner, ["lead.created"])
    await _lead(client, owner, "+919811144409")
    while await outbound.deliver_once(worker):
        pass
    got = {call.url.path: json.loads(call.content)["data"] for call in receiver.calls}
    assert "phone" not in got["/admin"]["customer"]
    assert "+919811144409" not in json.dumps(got["/admin"])
    assert got["/janus"]["customer"]["phone"] == "+919811144409"


async def test_a_webhook_text_reads_as_its_maker_sees_it_in_the_app(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    receiver: Receiver,
) -> None:
    from tests.helpers import accept_new, invite

    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "admin")
    hidden = await client.put(
        f"/v1/field-access/{role}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden", "owner": "hidden"}},
    )
    assert hidden.status_code == 200, hidden.text
    made = await client.post(
        "/v1/developers/webhooks",
        headers=admin,
        json={"url": "https://hooks.example.com/admin", "events": ["task.completed"]},
    )
    assert made.status_code == 201, made.text
    await _endpoint(client, owner, ["task.completed"])
    lead = await _lead(client, owner, "+919811144407")
    subject = "Call +919811144407 re ₹4,56,789"
    task = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "leadId": lead["id"],
            "contactId": lead["customerId"],
            "kind": "call",
            "subject": subject,
        },
    )
    assert task.status_code in (200, 201), task.text
    done = await client.post(
        f"/v1/activities/{task.json()['id']}/complete",
        headers=owner.headers,
        json={"outcome": "connected"},
    )
    assert done.status_code == 200, done.text
    while await outbound.deliver_once(worker):
        pass
    got = {call.url.path: json.loads(call.content)["data"] for call in receiver.calls}
    seen = (await client.get(f"/v1/activities/{task.json()['id']}", headers=admin)).json()
    shown = "Call (phone hidden) re ₹ (hidden)"
    assert got["/admin"]["task"]["subject"] == seen["subject"] == shown
    assert got["/janus"]["task"]["subject"] == subject
    # Whose task it is goes with Owner, as on the Admin's screens.
    assert "assignedTo" not in got["/admin"]["task"] and "assignedTo" not in seen
    assert got["/janus"]["task"]["assignedTo"]


async def test_a_webhook_whose_maker_left_or_is_unknown_carries_no_hidden_field(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    receiver: Receiver,
) -> None:
    from tests.helpers import accept_new, invite

    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    made = await client.post(
        "/v1/developers/webhooks",
        headers=admin,
        json={"url": "https://hooks.example.com/admin", "events": ["lead.created"]},
    )
    assert made.status_code == 201, made.text
    await _endpoint(client, owner, ["lead.created"])
    unknown = await _endpoint(
        client, owner, ["lead.created"], url="https://hooks.example.com/unknown"
    )
    async with admin_engine.begin() as connection:
        await connection.execute(
            text("UPDATE webhook_endpoints SET created_by = NULL WHERE id = :id"),
            {"id": int(unknown["id"])},
        )
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    rows = members["items"] if isinstance(members, dict) else members
    member = next(m for m in rows if m["email"] == "admin@example.com")
    off = await client.patch(
        f"/v1/members/{member['id']}", headers=owner.headers, json={"status": "disabled"}
    )
    assert off.status_code == 200, off.text

    await _lead(client, owner, "+919811144402")
    while await outbound.deliver_once(worker):
        pass
    got = {call.url.path: json.loads(call.content)["data"] for call in receiver.calls}
    # Nothing goes to the endpoint of someone no longer a member, and its delivery says why.
    assert "/admin" not in got
    async with admin_engine.connect() as connection:
        status, why = (
            await connection.execute(
                text("SELECT status, last_error FROM webhook_deliveries WHERE endpoint_id = :id"),
                {"id": int(made.json()["id"])},
            )
        ).one()
    assert status == "failed" and "no longer an active member" in why
    assert "phone" not in got["/unknown"]["customer"]
    assert "+919811144402" not in json.dumps(got["/unknown"])
    assert got["/janus"]["customer"]["phone"] == "+919811144402"


async def test_each_try_of_a_queued_delivery_follows_its_makers_access_then(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    receiver: Receiver,
) -> None:
    from tests.helpers import accept_new, invite

    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    made = await client.post(
        "/v1/developers/webhooks",
        headers=admin,
        json={"url": "https://hooks.example.com/admin", "events": ["lead.created"]},
    )
    assert made.status_code == 201, made.text
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    rows = members["items"] if isinstance(members, dict) else members
    member = next(m for m in rows if m["email"] == "admin@example.com")
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    role = next(r["id"] for r in roles if r["name"] == "admin")

    # Queued while the maker could see phones; the first try is busy, then phones are hidden
    # from their role: the retry carries no phone.
    receiver.answers = [500]
    await _lead(client, owner, "+919811144403")
    while await outbound.deliver_once(worker):
        pass
    assert "+919811144403" in receiver.calls[0].content.decode()
    hidden = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"phone": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text
    await _due_now(admin_engine)
    while await outbound.deliver_once(worker):
        pass
    retried = json.loads(receiver.calls[1].content)["data"]
    assert "phone" not in retried["customer"]
    assert "+919811144403" not in json.dumps(retried)

    # Queued while the maker was active, sent after they were disabled: nothing goes.
    await _lead(client, owner, "+919811144404")
    off = await client.patch(
        f"/v1/members/{member['id']}", headers=owner.headers, json={"status": "disabled"}
    )
    assert off.status_code == 200, off.text
    while await outbound.deliver_once(worker):
        pass
    assert len(receiver.calls) == 2
    async with admin_engine.connect() as connection:
        rows = (
            await connection.execute(
                text("SELECT status, last_error FROM webhook_deliveries ORDER BY id")
            )
        ).all()
    assert [r.status for r in rows] == ["delivered", "failed"]
    assert "no longer an active member" in rows[1].last_error
