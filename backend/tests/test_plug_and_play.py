"""Stores, payment gateways and chat alerts connected in Plugins, against stand-ins that sign and
post exactly as the provider's own documentation says."""

import base64
import hashlib
import hmac
import json
import os
import time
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

from janus_api.business import webhooks
from janus_api.developers import outbound
from janus_api.plugins import alerts
from janus_api.worker.service import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, signup

KEY = "provider-made-signing-key-0001"
SLACK = "https://hooks.slack.com/services/T000/B000/secretpart"
TEAMS = "https://prod-11.westus.logic.azure.com:443/workflows/abc/run?sig=secretpart"


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def drain(worker: async_sessionmaker[AsyncSession]) -> None:
    while await run_once(worker):
        pass


async def connect(client: httpx.AsyncClient, owner: Account, plugin: str) -> dict[str, Any]:
    made = await client.post(
        "/v1/plugins/connections",
        headers=owner.headers,
        json={"plugin": plugin, "label": f"{plugin} test"},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def account(client: httpx.AsyncClient, owner: Account, made: dict[str, Any]) -> Any:
    got = await client.get(f"/v1/plugins/connections/{made['id']}", headers=owner.headers)
    assert got.status_code == 200, got.text
    return got.json()


async def log(client: httpx.AsyncClient, owner: Account, made: dict[str, Any]) -> list[Any]:
    got = await client.get(f"/v1/plugins/connections/{made['id']}/events", headers=owner.headers)
    assert got.status_code == 200, got.text
    return list(got.json())


def path_of(made: dict[str, Any]) -> str:
    return str(made["endpoint"]["ingestUrl"]).split(":8000", 1)[-1]


def b64(secret: str, body: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


async def paste_key(client: httpx.AsyncClient, owner: Account, made: dict[str, Any]) -> None:
    saved = await client.put(
        f"/v1/plugins/connections/{made['id']}/signing-key",
        headers=owner.headers,
        json={"key": KEY},
    )
    assert saved.status_code == 200, saved.text
    assert KEY not in saved.text and saved.json()["endpoint"]["keySaved"] is True


async def leads(admin_engine: AsyncEngine) -> list[Any]:
    async with admin_engine.connect() as db:
        return list(
            (
                await db.execute(
                    text(
                        "SELECT c.name, c.phone_e164, c.email, l.requirement FROM leads l "
                        "JOIN contacts c ON c.id = l.contact_id ORDER BY l.id"
                    )
                )
            ).all()
        )


# ── Stores ───────────────────────────────────────────────────────────────────────────────────

SHOPIFY_ORDER = {
    "id": 820982911946154508,
    "name": "#1001",
    "currency": "INR",
    "total_price": "2499.00",
    "email": "neha@example.in",
    "phone": None,
    "browser_ip": "49.36.1.1",
    "customer": {"id": 1, "first_name": "Neha", "last_name": "Rao", "email": "neha@example.in"},
    "billing_address": {"name": "Neha Rao", "phone": "98111 44402", "company": "Rao Designs"},
    "shipping_address": {"city": "Pune", "address1": "12 MG Road"},
    "line_items": [{"title": "Brass lamp", "name": "Brass lamp - Large", "quantity": 2}],
}


async def shopify(
    client: httpx.AsyncClient, path: str, payload: dict[str, Any], topic: str, key: str = KEY
) -> httpx.Response:
    body = json.dumps(payload).encode()
    return await client.post(
        path,
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Shopify-Topic": topic,
            "X-Shopify-Hmac-Sha256": b64(key, body),
        },
    )


async def test_a_shopify_order_becomes_one_lead(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    made = await connect(client, owner, "shopify")
    assert made["secret"] is None and made["endpoint"]["keyFromProvider"] is True
    assert made["health"] == "needs_attention" and "Paste the key" in made["healthReason"]
    path = path_of(made)
    assert (await shopify(client, path, SHOPIFY_ORDER, "orders/create")).status_code == 401
    await paste_key(client, owner, made)
    wrong = await shopify(client, path, SHOPIFY_ORDER, "orders/create", key="x" * 30)
    assert wrong.status_code == 401
    for _ in range(2):  # Shopify sends again when it is not sure.
        assert (await shopify(client, path, SHOPIFY_ORDER, "orders/create")).status_code == 200
    # Another topic, and an order that names nobody, are answered and make nothing.
    assert (await shopify(client, path, {"id": 5}, "products/update")).status_code == 200
    walk_in = {"id": 6, "name": "#1002", "total_price": "10.00"}
    assert (await shopify(client, path, walk_in, "orders/create")).status_code == 200
    await drain(worker)
    (lead,) = await leads(admin_engine)
    assert (lead.name, lead.phone_e164, lead.email) == (
        "Neha Rao",
        "+919811144402",
        "neha@example.in",
    )
    assert "Order #1001 · ₹2,499.00" in lead.requirement
    assert "2 × Brass lamp - Large" in lead.requirement
    async with admin_engine.connect() as db:
        kept = str((await db.execute(text("SELECT payload FROM raw_events"))).scalars().all())
    assert "MG Road" not in kept and "49.36.1.1" not in kept
    assert (await account(client, owner, made))["health"] == "connected"
    # Its key comes from Shopify, so Janus cannot make a new one.
    rotated = await client.post(
        f"/v1/plugins/connections/{made['id']}/rotate-secret", headers=owner.headers
    )
    assert rotated.status_code == 422


async def test_woocommerce_ping_and_orders(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    made = await connect(client, owner, "woocommerce")
    assert made["secretKind"] == "signing_secret" and made["secret"]
    path = path_of(made)
    ping = await client.post(
        path,
        content=b"webhook_id=12",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert ping.status_code == 200
    order = {
        "id": 727,
        "number": "727",
        "currency": "INR",
        "total": "999.50",
        "billing": {"first_name": "Asif", "last_name": "Khan", "phone": "9811144403"},
        "line_items": [{"name": "Desk", "quantity": 1}],
    }
    body = json.dumps(order).encode()
    headers = {"Content-Type": "application/json", "X-WC-Webhook-Topic": "order.created"}
    unsigned = await client.post(path, content=body, headers=headers)
    assert unsigned.status_code == 401
    headers["X-WC-Webhook-Signature"] = b64(made["secret"], body)
    assert (await client.post(path, content=body, headers=headers)).status_code == 200
    await drain(worker)
    (lead,) = await leads(admin_engine)
    assert lead.name == "Asif Khan" and "Order #727 · ₹999.50" in lead.requirement


# ── Payments ─────────────────────────────────────────────────────────────────────────────────

INVOICE = {
    "customer": "Asha Traders",
    "customer_company": "",
    "deal_ref": None,
    "invoice_date": "2026-11-05",
    "due_date": "2026-12-05",
    "same_state": True,
    "lines": [{"item": "Work", "hsn": "9983", "qty": 1, "rate_paise": 100000, "gst_rate": 18}],
}


async def invoice(client: httpx.AsyncClient, owner: Account, key: str) -> dict[str, Any]:
    made = await client.post(
        "/v1/finance/invoices", headers={**owner.headers, "Idempotency-Key": key}, json=INVOICE
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def due(client: httpx.AsyncClient, owner: Account, number: str) -> int:
    rows = (await client.get("/v1/finance/invoices", headers=owner.headers)).json()
    return int(next(r["due_paise"] for r in rows if r["number"] == number))


def razorpay_body(payment_id: str, paise: int, **entity: Any) -> bytes:
    return json.dumps(
        {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": payment_id,
                        "amount": paise,
                        "currency": "INR",
                        "method": "upi",
                        "email": "payer@example.in",
                        "contact": "+919811144404",
                        "notes": [],
                        "created_at": 1796000000,
                        **entity,
                    }
                }
            },
        }
    ).encode()


async def test_razorpay_payments_go_on_the_invoice_they_name(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    first, second = await invoice(client, owner, "a"), await invoice(client, owner, "b")
    total = first["total_paise"]
    made = await connect(client, owner, "razorpay")
    assert made["routes"] == [] and made["health"] == "connected", made
    path, secret = path_of(made), made["secret"]

    async def pay(body: bytes, key: str = secret) -> int:
        signature = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
        answer = await client.post(path, content=body, headers={"X-Razorpay-Signature": signature})
        return answer.status_code

    named = razorpay_body("pay_1", 50000, notes={"invoice": first["number"], "who": "Asha 98111"})
    assert await pay(named, "wrong-secret") == 401
    assert await pay(named) == 200
    assert await pay(named) == 200  # sent again
    assert await due(client, owner, first["number"]) == total - 50000

    # Names nobody; more than is due; two invoices at once: nothing touches the books.
    assert await pay(razorpay_body("pay_2", 100, description="Thanks")) == 200
    assert await pay(razorpay_body("pay_3", total, description=f"For {first['number']}")) == 200
    both = f"{first['number']}, {second['number']}"
    assert await pay(razorpay_body("pay_4", 100, description=both)) == 200
    assert await due(client, owner, first["number"]) == total - 50000
    assert await due(client, owner, second["number"]) == total

    events = await log(client, owner, made)
    assert [e["status"] for e in events] == ["failed", "failed", "processed", "processed"]
    assert "more than one invoice" in events[0]["summary"]
    assert "more than is still due" in events[1]["summary"]
    assert "names no invoice" in events[2]["summary"] and events[2]["retryable"]
    assert "₹500.00" in events[3]["summary"] and first["number"] in events[3]["summary"]
    assert (await account(client, owner, made))["health"] == "needs_attention"

    async with admin_engine.connect() as db:
        kept = str((await db.execute(text("SELECT payload FROM raw_events"))).scalars().all())
        rows = (
            await db.execute(
                text("SELECT method, reference, recorded_by_name FROM finance_payments")
            )
        ).all()
    assert "payer@example.in" not in kept and "9811144404" not in kept and "Asha" not in kept
    assert [tuple(r) for r in rows] == [("UPI", "pay_1", "Razorpay")]

    # Retrying the one that is over changes nothing until the invoice does.
    again = await client.post(
        f"/v1/plugins/connections/{made['id']}/events/{events[1]['id']}/retry",
        headers=owner.headers,
    )
    assert again.status_code == 200 and again.json()["status"] == "failed", again.text


async def test_a_payment_that_came_before_its_invoice_is_recorded_on_retry(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    made = await connect(client, owner, "cashfree")
    path = path_of(made)
    body = json.dumps(
        {
            "type": "PAYMENT_SUCCESS_WEBHOOK",
            "data": {
                "order": {"order_id": "INV-2026-0101", "order_tags": None},
                "payment": {
                    "cf_payment_id": 1453002795,
                    "payment_status": "SUCCESS",
                    "payment_amount": 1180.00,
                    "payment_currency": "INR",
                    "payment_time": "2026-11-20T23:50:00+05:30",
                    "payment_group": "net_banking",
                },
            },
        }
    ).encode()
    stamp = str(int(time.time() * 1000))

    async def send(key: str) -> int:
        headers = {
            "x-webhook-timestamp": stamp,
            "x-webhook-signature": b64(key, stamp.encode() + body),
        }
        return (await client.post(path, content=body, headers=headers)).status_code

    assert await send(KEY) == 401  # the key is not pasted yet
    await paste_key(client, owner, made)
    assert await send(KEY) == 200
    (event,) = await log(client, owner, made)
    assert event["result"] == "payment_unmatched"
    raised = await invoice(client, owner, "late")
    assert raised["number"] == "INV-2026-0101" and raised["total_paise"] == 118000
    retried = await client.post(
        f"/v1/plugins/connections/{made['id']}/events/{event['id']}/retry", headers=owner.headers
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["result"] == "payment_recorded"
    rows = (await client.get("/v1/finance/invoices", headers=owner.headers)).json()
    assert rows[0]["due_paise"] == 0
    assert rows[0]["payments"][0]["paid_on"] == "2026-11-20"
    assert rows[0]["payments"][0]["method"] == "Bank transfer"


# ── Slack and Teams ──────────────────────────────────────────────────────────────────────────


class Channel:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return httpx.Response(self.status)


@pytest.fixture
def channel(monkeypatch: pytest.MonkeyPatch) -> Channel:
    got = Channel()

    async def lookup(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(webhooks, "TRANSPORT", httpx.MockTransport(got))
    monkeypatch.setattr(webhooks, "RESOLVE", lookup)
    return got


async def alert(client: httpx.AsyncClient, owner: Account, plugin: str, url: str) -> httpx.Response:
    return await client.post(
        "/v1/plugins/alerts",
        headers=owner.headers,
        json={"plugin": plugin, "label": "#sales", "url": url, "events": ["lead.created"]},
    )


async def new_lead(client: httpx.AsyncClient, owner: Account, phone: str) -> None:
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": phone},
        json={"name": "<!channel> Gupta", "phone": phone, "requirement": "MS pipes & more"},
    )
    assert made.status_code == 201, made.text


async def test_slack_gets_a_message_per_new_lead(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    channel: Channel,
) -> None:
    owner = await signup(client, mailbox)
    assert (await alert(client, owner, "slack", "https://example.com/hook")).status_code == 422
    channel.status = 404
    refused = await alert(client, owner, "slack", SLACK)
    assert refused.status_code == 422 and "404" in refused.json()["error"]["message"]
    assert (await client.get("/v1/plugins/connections", headers=owner.headers)).json() == []

    channel.status = 200
    connected = await alert(client, owner, "slack", SLACK)
    assert connected.status_code == 201, connected.text
    made = connected.json()
    assert made["health"] == "connected" and "secretpart" not in connected.text
    assert "x-janus-signature" not in channel.calls[-1].headers
    async with admin_engine.connect() as db:
        stored = (
            await db.execute(text("SELECT url, secret_encrypted FROM webhook_endpoints"))
        ).one()
    assert "secretpart" not in stored.url and "secretpart" not in stored.secret_encrypted
    # It is not a developer webhook, and cannot be read or changed as one.
    assert (await client.get("/v1/developers/webhooks", headers=owner.headers)).json() == []

    await new_lead(client, owner, "+919811144405")
    assert await outbound.deliver_once(worker)
    sent = json.loads(channel.calls[-1].content)
    assert "9811144405" not in str(sent)
    assert "<!channel>" not in sent["text"] and "&lt;!channel&gt; Gupta" in sent["text"]
    assert sent["blocks"][0]["text"]["type"] == "plain_text"
    assert "/leads/" in sent["blocks"][1]["elements"][0]["text"]
    assert (await account(client, owner, made))["healthReason"] == "Working."

    # Choose other events: a new lead says nothing any more.
    url = f"/v1/plugins/connections/{made['id']}/alerts"
    changed = await client.put(url, headers=owner.headers, json={"events": ["deal.won"]})
    assert changed.status_code == 200 and changed.json()["events"] == ["deal.won"]
    await new_lead(client, owner, "+919811144406")
    assert not await outbound.deliver_once(worker)

    # A test posts now; disconnected, nothing is sent, and it comes back in one click.
    base = f"/v1/plugins/connections/{made['id']}"
    tested = await client.post(f"{base}/test", headers=owner.headers, json={})
    assert tested.json()["ok"] is True, tested.text
    assert (await client.post(f"{base}/disconnect", headers=owner.headers)).status_code == 204
    assert (await account(client, owner, made))["health"] == "disconnected"
    back = await client.post(f"{base}/reconnect", headers=owner.headers)
    assert back.status_code == 200 and back.json()["health"] == "connected", back.text


async def test_teams_gets_a_card_and_old_connectors_are_refused(
    client: httpx.AsyncClient, mailbox: Mailbox, channel: Channel
) -> None:
    owner = await signup(client, mailbox)
    old = await alert(
        client, owner, "microsoft_teams", "https://acme.webhook.office.com/webhookb2/x"
    )
    assert old.status_code == 422 and "switched off" in old.json()["error"]["message"]
    channel.status = 202
    made = await alert(client, owner, "microsoft_teams", TEAMS)
    assert made.status_code == 201, made.text
    card = json.loads(channel.calls[-1].content)["attachments"][0]
    assert card["contentType"] == "application/vnd.microsoft.card.adaptive"
    assert card["content"]["type"] == "AdaptiveCard"


def test_alert_words() -> None:
    title, body, link = alerts.lines(
        "deal.won",
        {
            "deal": {"id": "7", "name": "Pipes", "amount": "125000.00"},
            "customer": {"id": "3", "name": "Gupta", "phone": "+919811144407"},
        },
    )
    assert (title, body) == ("Deal won", ["Gupta", "Pipes · ₹125,000"])
    assert link.endswith("/deals/7?workspace=crm-sales")
    # A value the person may not see is simply not there.
    assert alerts.lines("deal.won", {"deal": {"id": "7", "name": "Pipes"}})[1] == ["Pipes"]


async def test_calendars_point_to_each_persons_own_page(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    catalog = (await client.get("/v1/plugins/catalog", headers=owner.headers)).json()
    by_key = {p["key"]: p for c in catalog for p in c["plugins"]}
    assert by_key["google_calendar"]["page"] == "/account/calendar"
    for key in ("shopify", "woocommerce", "razorpay", "cashfree", "slack", "microsoft_teams"):
        assert by_key[key]["availability"] == "available", key
    for key in ("tally", "zoho_books", "bank_statements", "amazon_seller", "linkedin_lead_gen"):
        assert by_key[key]["availability"] == "later", key
