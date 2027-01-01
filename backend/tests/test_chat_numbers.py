"""Customer chats, phase 4: several numbers per company, Embedded Signup with one app-level
webhook for every company, and routing problems (131070) shown on the number."""

import hashlib
import hmac
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from time import time
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.whatsapp import meta
from janus_api.whatsapp.worker import run_once as send_once
from janus_api.worker.service import run_once as ingest_once
from tests.conftest import Mailbox
from tests.helpers import Account, signup

APP_SECRET = "our-tech-provider-app-secret"


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Meta's Graph API, answered locally; records what was asked."""
    state: dict[str, Any] = {"calls": [], "sent": [], "refuse": None}

    async def fake(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        state["calls"].append((method, path))
        if path.endswith("/phone_numbers"):
            return {
                "data": [
                    {"id": pid, "display_phone_number": f"+91 {pid}", "verified_name": "Shop"}
                    for pid in ("111111111", "222222222")
                ]
            }
        if path.endswith("/messages"):
            if state["refuse"]:
                raise ApiError(state["refuse"], "Refused", 422)
            state["sent"].append(kwargs["payload"])
            return {"messages": [{"id": f"wamid.out-{len(state['sent'])}"}]}
        if path.endswith("/subscribed_apps") or path.endswith("/register"):
            return {"success": True}
        return {"display_phone_number": "+91 98765 33333", "verified_name": "Signup Shop"}

    async def exchange(app_id: str, secret: str, code: str) -> str:
        assert code == "one-time-code-from-meta"
        return "business-token-from-signup"

    monkeypatch.setattr(meta, "request", fake)
    monkeypatch.setattr(meta, "exchange_code", exchange)
    settings = get_settings()
    for key, value in {
        "meta_graph_version": "v99.0",
        "meta_app_id": "1234",
        "meta_app_secret": SecretStr(APP_SECRET),
        "meta_es_config_id": "5678",
        "meta_webhook_verify_token": SecretStr("app-verify-token"),
    }.items():
        monkeypatch.setattr(settings, key, value)
    return state


async def _manual_number(
    client: httpx.AsyncClient, owner: Account, phone_id: str, label: str
) -> dict[str, Any]:
    made = await client.put(
        "/v1/whatsapp/connection",
        headers=owner.headers,
        json={
            "wabaId": "987654321",
            "phoneNumberId": phone_id,
            "accessToken": "test-access-token-for-meta",
            "appSecret": "local-meta-app-secret",
            "label": label,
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
    return dict(made.json())


def _message(phone_id: str, sender: str, text: str) -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "987654321",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": phone_id},
                            "messages": [
                                {
                                    "id": f"wamid.{phone_id}.{text}",
                                    "from": sender,
                                    "timestamp": str(int(time())),
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def _signed(body: bytes, secret: str) -> dict[str, str]:
    return {
        "X-Hub-Signature-256": "sha256="
        + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    }


async def test_a_company_can_have_several_numbers(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    graph: dict[str, Any],
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    sales = await _manual_number(client, owner, "111111111", "Sales")
    support = await _manual_number(client, owner, "222222222", "Support")
    listed = (await client.get("/v1/whatsapp/numbers", headers=owner.headers)).json()
    assert [(n["label"], n["isDefault"]) for n in listed] == [("Sales", True), ("Support", False)]
    assert "session" in listed[0]["capabilities"]

    # A customer writes to the Support number: the chat is on Support.
    body = json.dumps(_message("222222222", "919811100000", "Help")).encode()
    callback = httpx.URL(support["callbackUrl"]).path
    assert (
        await client.post(callback, content=body, headers=_signed(body, "local-meta-app-secret"))
    ).status_code == 200
    assert await ingest_once(worker)
    on_support = (
        await client.get(
            f"/v1/whatsapp/conversations?number_id={support['id']}", headers=owner.headers
        )
    ).json()
    assert len(on_support) == 1 and on_support[0]["numberLabel"] == "Support"
    assert (
        await client.get(
            f"/v1/whatsapp/conversations?number_id={sales['id']}", headers=owner.headers
        )
    ).json() == []
    # Replying goes out from the number the customer wrote to.
    reply = await client.post(
        f"/v1/whatsapp/conversations/{on_support[0]['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "support-reply"},
        json={"kind": "text", "body": "Hello from support"},
    )
    assert reply.status_code == 202, reply.text
    assert await send_once(worker)
    assert graph["calls"][-1] == ("POST", "222222222/messages")

    # Support becomes the default; disconnecting it hands the default back to Sales.
    made_default = await client.patch(
        f"/v1/whatsapp/numbers/{support['id']}", headers=owner.headers, json={"isDefault": True}
    )
    assert made_default.json()["isDefault"]
    gone = await client.delete(f"/v1/whatsapp/numbers/{support['id']}", headers=owner.headers)
    assert gone.status_code == 204, gone.text
    after = {
        n["label"]: n
        for n in (await client.get("/v1/whatsapp/numbers", headers=owner.headers)).json()
    }
    assert after["Sales"]["isDefault"] and after["Support"]["status"] == "disconnected"

    # Replies refused because the number is routed to another provider: shown on the number.
    graph["refuse"] = "meta_131070"
    await client.post(
        f"/v1/whatsapp/conversations/{on_support[0]['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "routed-away"},
        json={"kind": "text", "body": "Are you there?"},
    )
    body = json.dumps(_message("111111111", "919811100001", "Hi sales")).encode()
    await client.post(
        httpx.URL(sales["callbackUrl"]).path,
        content=body,
        headers=_signed(body, "local-meta-app-secret"),
    )
    assert await ingest_once(worker)
    chat = (
        await client.get(
            f"/v1/whatsapp/conversations?number_id={sales['id']}", headers=owner.headers
        )
    ).json()[0]
    await client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "to-sales"},
        json={"kind": "text", "body": "Hi"},
    )
    assert await send_once(worker)
    sales_now = next(
        n
        for n in (await client.get("/v1/whatsapp/numbers", headers=owner.headers)).json()
        if n["label"] == "Sales"
    )
    assert sales_now["routingStatus"] == "not_routed"


async def test_connect_with_facebook_and_one_webhook_for_every_company(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    graph: dict[str, Any],
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    other = await signup(client, mailbox, "other@example.com")
    config = (await client.get("/v1/whatsapp/embedded-signup", headers=owner.headers)).json()
    limits = config.pop("limits")
    assert config == {"enabled": True, "appId": "1234", "configId": "5678", "graphVersion": "v99.0"}
    # Meta's number and onboarding limits are said before anyone starts.
    assert any("2 WhatsApp numbers" in line for line in limits)

    made = await client.post(
        "/v1/whatsapp/embedded-signup",
        headers=owner.headers,
        json={
            "code": "one-time-code-from-meta",
            "wabaId": "555000111",
            "phoneNumberId": "333333333",
            "label": "Main",
        },
    )
    assert made.status_code == 201, made.text
    assert made.json()["provider"] == "meta_es" and made.json()["status"] == "connected"
    assert ("POST", "555000111/subscribed_apps") in graph["calls"]
    assert ("POST", "333333333/register") in graph["calls"]

    # The business keeps the WhatsApp Business app on its number: no re-registration.
    graph["calls"].clear()
    coexist = await client.post(
        "/v1/whatsapp/embedded-signup",
        headers=other.headers,
        json={
            "code": "one-time-code-from-meta",
            "wabaId": "555000222",
            "phoneNumberId": "444444444",
            "coexistence": True,
        },
    )
    assert coexist.status_code == 201, coexist.text
    assert not any(path.endswith("/register") for _, path in graph["calls"])

    # Meta checks the app callback once.
    check = await client.get(
        "/v1/ingest/whatsapp-app",
        params={
            "hub.mode": "subscribe",
            "hub.challenge": "42",
            "hub.verify_token": "app-verify-token",
        },
    )
    assert check.text == "42"
    assert (
        await client.get(
            "/v1/ingest/whatsapp-app",
            params={"hub.mode": "subscribe", "hub.challenge": "42", "hub.verify_token": "nope"},
        )
    ).status_code == 403

    # One call carrying both companies' messages: each lands only with its owner.
    first = _message("333333333", "919822200000", "Hello owner")
    second = _message("444444444", "919822200001", "Hello other")
    first["entry"] += second["entry"]
    body = json.dumps(first).encode()
    assert (
        await client.post("/v1/ingest/whatsapp-app", content=body, headers=_signed(body, "wrong"))
    ).status_code == 401
    assert (
        await client.post(
            "/v1/ingest/whatsapp-app", content=body, headers=_signed(body, APP_SECRET)
        )
    ).status_code == 200
    while await ingest_once(worker):
        pass
    mine = (await client.get("/v1/whatsapp/conversations", headers=owner.headers)).json()
    theirs = (await client.get("/v1/whatsapp/conversations", headers=other.headers)).json()
    assert [c["lastMessageBody"] for c in mine] == ["Hello owner"]
    assert [c["lastMessageBody"] for c in theirs] == ["Hello other"]


@pytest.fixture
def bsp_http(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every provider HTTP call, answered locally in each provider's documented shape."""
    from janus_api.whatsapp.providers import bsp

    calls: list[dict[str, Any]] = []

    async def fake_call(method: str, url: str, headers: dict[str, str], **kw: Any) -> Any:
        calls.append({"method": method, "url": url, "headers": headers, **kw})
        if "message_templates" in url:
            return {"data": []}
        if url.endswith("/v1/configs/webhook"):
            return {}
        if url.endswith("/messages") and "360dialog" in url:
            return {"messages": [{"id": f"wamid.d360-{len(calls)}"}]}
        if "wati.io" in url and url.endswith("/messageTemplates"):
            return {
                "templates": [
                    {
                        "name": "order_update",
                        "status": "APPROVED",
                        "body": "Hi {{name}}, order {{order}} is ready",
                        "language_option": {"value": "en"},
                        "custom_params": [{"name": "name"}, {"name": "order"}],
                    }
                ]
            }
        if "wati.io" in url and url.endswith("/messages/text"):
            return {"message": {"id": "wati-msg-1"}}
        if "wati.io" in url and url.endswith("/messageTemplates/send"):
            return {"success": True, "errors": []}
        if "gupshup.io" in url and url.endswith("/template/list"):
            return {
                "status": "success",
                "templates": [
                    {
                        "elementName": "order_update",
                        "languageCode": "en",
                        "data": "Hi {{1}}, order {{2}} is ready",
                        "status": "APPROVED",
                    }
                ],
            }
        if "gupshup.io" in url and url.endswith("/v3/message"):
            return {"messages": [{"id": "gs-77"}], "messaging_product": "whatsapp"}
        if url.endswith("/v2/templates"):
            return []
        if "aisensy.com" in url and url.endswith("/messages"):
            return {"messages": [{"id": "wamid.aisensy-1"}]}
        return {}

    monkeypatch.setattr(bsp, "call", fake_call)
    return calls


async def _connect(
    client: httpx.AsyncClient, owner: Account, body: dict[str, Any]
) -> httpx.Response:
    return await client.post("/v1/whatsapp/numbers/provider", headers=owner.headers, json=body)


async def test_numbers_on_other_providers_send_and_receive(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    graph: dict[str, Any],
    bsp_http: list[dict[str, Any]],
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)

    # 360dialog: key checked, webhook (with our secret header) set by Janus itself.
    d360 = await _connect(
        client,
        owner,
        {"provider": "360dialog", "label": "360", "apiKey": "d360-key-abc", "phone": "9876500001"},
    )
    assert d360.status_code == 201, d360.text
    number = d360.json()
    assert number["webhookRegistered"] and number["verifyToken"] is None
    hook = next(c for c in bsp_http if c["url"].endswith("/v1/configs/webhook"))
    secret = hook["json_body"]["headers"]["x-janus-webhook-secret"]
    assert hook["json_body"]["url"] == number["callbackUrl"]
    assert all(c["headers"]["D360-API-KEY"] == "d360-key-abc" for c in bsp_http)

    path = httpx.URL(number["callbackUrl"]).path
    body = json.dumps(_message("x", "919833300000", "Hi via 360")).encode()
    assert (await client.post(path, content=body)).status_code == 401  # no secret header
    assert (
        await client.post(path, content=body, headers={"X-Janus-Webhook-Secret": secret})
    ).status_code == 200
    assert await ingest_once(worker)
    chat = (
        await client.get(
            f"/v1/whatsapp/conversations?number_id={number['id']}", headers=owner.headers
        )
    ).json()[0]
    assert chat["lastMessageBody"] == "Hi via 360"
    await client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "d360-reply"},
        json={"kind": "text", "body": "Hello from Janus"},
    )
    assert await send_once(worker)
    sent = bsp_http[-1]
    assert sent["url"] == "https://waba-v2.360dialog.io/messages"
    assert sent["json_body"]["text"]["body"] == "Hello from Janus"

    # WATI: only its own hosts are accepted for the API address.
    evil = await _connect(
        client,
        owner,
        {
            "provider": "wati",
            "apiKey": "wati-token-123",
            "phone": "9876500002",
            "apiHost": "https://attacker.example.com",
        },
    )
    assert evil.json()["error"]["code"] == "api_host_invalid"
    wati = await _connect(
        client,
        owner,
        {
            "provider": "wati",
            "label": "WATI",
            "apiKey": "wati-token-123",
            "phone": "9876500002",
            "apiHost": "live-mt-server.wati.io/123456",
        },
    )
    assert wati.status_code == 201, wati.text
    wpath = httpx.URL(wati.json()["callbackUrl"]).path
    inbound = {
        "eventType": "message",
        "id": "wati-in-1",
        "whatsappMessageId": "wamid.wati-in-1",
        "waId": "919833300001",
        "senderName": "Meera",
        "text": "Need a quote",
        "type": "text",
        "timestamp": str(int(time())),
    }
    assert (await client.post(wpath, json=inbound)).status_code == 200
    assert await ingest_once(worker)
    wchat = (
        await client.get(
            f"/v1/whatsapp/conversations?number_id={wati.json()['id']}", headers=owner.headers
        )
    ).json()[0]
    assert wchat["name"] == "Meera" and wchat["lastMessageBody"] == "Need a quote"
    await client.patch(
        f"/v1/contacts/{wchat['contactId']}/consent",
        headers=owner.headers,
        json={"whatsappOptIn": True, "consentSource": "test"},
    )
    queued = await client.post(
        f"/v1/whatsapp/conversations/{wchat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "wati-template"},
        json={
            "kind": "template",
            "templateName": "order_update",
            "language": "en",
            "parameters": ["Meera", "A-17"],
            "optInConfirmed": True,
        },
    )
    assert queued.status_code == 202, queued.text
    assert queued.json()["body"] == "Hi Meera, order A-17 is ready"
    assert await send_once(worker)
    send = bsp_http[-1]
    assert send["url"] == "https://live-mt-server.wati.io/123456/api/ext/v3/messageTemplates/send"
    recipient = send["json_body"]["recipients"][0]
    assert recipient["custom_params"] == [
        {"name": "name", "value": "Meera"},
        {"name": "order", "value": "A-17"},
    ]
    # WATI's delivery event names our local id; it finds the message.
    delivered = {
        "eventType": "sentMessageDELIVERED_v2",
        "id": "wati-out-9",
        "localMessageId": recipient["local_message_id"],
        "timestamp": str(int(time())),
    }
    assert (await client.post(wpath, json=delivered)).status_code == 200
    assert await ingest_once(worker)
    rows = (
        await client.get(
            f"/v1/whatsapp/conversations/{wchat['id']}/messages", headers=owner.headers
        )
    ).json()
    assert next(r for r in rows if r["kind"] == "template")["status"] == "delivered"

    # Interakt: signed customer messages come in; Janus cannot reply there and says so.
    interakt = await _connect(
        client,
        owner,
        {
            "provider": "interakt",
            "label": "Interakt",
            "apiKey": "interakt-key",
            "phone": "9876500003",
        },
    )
    assert interakt.status_code == 201
    signing = interakt.json()["verifyToken"]
    assert signing and interakt.json()["capabilities"] == ["inbound"]
    event = json.dumps(
        {
            "type": "message_received",
            "data": {
                "customer": {"channel_phone_number": "919833300002", "traits": {"name": "Ravi"}},
                "message": {
                    "id": "ik-1",
                    "received_at_utc": "2026-11-29T10:00:00Z",
                    "message_content_type": "Text",
                    "message": "Is it in stock?",
                },
            },
        }
    ).encode()
    ipath = httpx.URL(interakt.json()["callbackUrl"]).path
    assert (
        await client.post(ipath, content=event, headers={"Interakt-Signature": "sha256=bad"})
    ).status_code == 401
    good = hmac.new(signing.encode(), event, hashlib.sha256).hexdigest()
    assert (
        await client.post(ipath, content=event, headers={"Interakt-Signature": f"sha256={good}"})
    ).status_code == 200
    assert await ingest_once(worker)
    ichat = (
        await client.get(
            f"/v1/whatsapp/conversations?number_id={interakt.json()['id']}", headers=owner.headers
        )
    ).json()[0]
    refused = await client.post(
        f"/v1/whatsapp/conversations/{ichat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "ik-reply"},
        json={"kind": "text", "body": "Yes"},
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "provider_unsupported"


async def _chat(client: httpx.AsyncClient, owner: Account, number_id: str) -> dict[str, Any]:
    listed = await client.get(
        f"/v1/whatsapp/conversations?number_id={number_id}", headers=owner.headers
    )
    row: dict[str, Any] = listed.json()[0]
    return row


async def _last(client: httpx.AsyncClient, owner: Account, chat_id: str) -> dict[str, Any]:
    listed = await client.get(
        f"/v1/whatsapp/conversations/{chat_id}/messages", headers=owner.headers
    )
    row: dict[str, Any] = listed.json()[-1]
    return row


async def _reply(client: httpx.AsyncClient, owner: Account, chat_id: str, key: str) -> None:
    sent = await client.post(
        f"/v1/whatsapp/conversations/{chat_id}/messages",
        headers={**owner.headers, "Idempotency-Key": key},
        json={"kind": "text", "body": "Hello from Janus"},
    )
    assert sent.status_code == 202, sent.text


async def test_gupshup_number(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    graph: dict[str, Any],
    bsp_http: list[dict[str, Any]],
    worker: async_sessionmaker[AsyncSession],
) -> None:
    """Shapes from partner-docs.gupshup.io (v3 message, subscription, template list, events)."""
    owner = await signup(client, mailbox)
    connect = {"provider": "gupshup", "apiKey": "sk_gupshup_key", "phone": "9876500003"}
    unnamed = await _connect(client, owner, connect)
    assert unnamed.json()["error"]["code"] == "provider_config_missing"
    made = await _connect(client, owner, {**connect, "appId": "app-1"})
    assert made.status_code == 201, made.text
    number = made.json()
    assert number["webhookRegistered"]
    base = "https://partner.gupshup.io/partner/app/app-1"
    hook = next(c for c in bsp_http if c["url"] == f"{base}/subscription")
    assert hook["data"]["url"] == number["callbackUrl"] and hook["data"]["version"] == "3"
    assert hook["headers"]["Authorization"] == "sk_gupshup_key"
    secret = json.loads(hook["data"]["meta"])
    path = httpx.URL(number["callbackUrl"]).path

    def event(value: dict[str, Any]) -> dict[str, Any]:
        value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "9"}, **value}
        return {
            "object": "whatsapp_business_account",
            "gs_app_id": "app-1",
            "entry": [{"id": "1", "changes": [{"field": "messages", "value": value}]}],
        }

    hello = event(
        {
            "contacts": [{"profile": {"name": "Ravi"}, "wa_id": "919833300003"}],
            "messages": [
                {
                    "from": "919833300003",
                    "id": "wamid.gs-in",
                    "timestamp": str(int(time())),
                    "type": "text",
                    "text": {"body": "Price?"},
                }
            ],
        }
    )
    assert (await client.post(path, json=hello)).status_code == 401
    assert (await client.post(path, json=hello, headers=secret)).status_code == 200
    assert await ingest_once(worker)
    chat = await _chat(client, owner, number["id"])
    assert chat["name"] == "Ravi" and chat["lastMessageBody"] == "Price?"
    await _reply(client, owner, chat["id"], "gupshup-reply")
    assert await send_once(worker)
    assert bsp_http[-1]["url"] == f"{base}/v3/message"
    assert bsp_http[-1]["json_body"]["text"]["body"] == "Hello from Janus"

    # The send answered with Gupshup's id; updates name it as gs_id beside WhatsApp's own id.
    for status in ("delivered", "read"):
        update = event(
            {
                "statuses": [
                    {
                        "gs_id": "gs-77",
                        "id": "wamid.gs-out",
                        "recipient_id": "919833300003",
                        "status": status,
                        "timestamp": str(int(time())),
                    }
                ]
            }
        )
        assert (await client.post(path, json=update, headers=secret)).status_code == 200
        assert await ingest_once(worker)
        assert (await _last(client, owner, chat["id"]))["status"] == status


async def test_doubletick_number(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    graph: dict[str, Any],
    bsp_http: list[dict[str, Any]],
    worker: async_sessionmaker[AsyncSession],
) -> None:
    """Shapes from docs.doubletick.io (text, webhook register, messaging webhooks)."""
    owner = await signup(client, mailbox)
    made = await _connect(
        client,
        owner,
        {"provider": "doubletick", "apiKey": "doubletick-key", "phone": "9876500004"},
    )
    assert made.status_code == 201, made.text
    number = made.json()
    hook = next(c for c in bsp_http if c["url"].endswith("/v2/webhook/register"))["json_body"]
    assert hook["url"] == number["callbackUrl"] and hook["wabaNumbers"] == ["919876500004"]
    assert hook["webhookEvents"] == ["MESSAGE_RECEIVED", "MESSAGE_STATUS_UPDATE"]
    path, secret = httpx.URL(number["callbackUrl"]).path, hook["headers"]
    moment = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def received(ident: str, message: dict[str, Any]) -> dict[str, Any]:
        return {
            "to": "919876500004",
            "from": "919833300004",
            "messageId": ident,
            "dtMessageId": f"dt-{ident}",
            "receivedAt": moment,
            "contact": {"name": "Sana"},
            "integrationType": "WHATSAPP",
            "message": message,
        }

    hello = received("wamid.dt-1", {"type": "TEXT", "text": "Is it open?"})
    assert (await client.post(path, json=hello)).status_code == 401
    assert (await client.post(path, json=hello, headers=secret)).status_code == 200
    place = {"type": "LOCATION", "latitude": 28.6, "longitude": 77.2, "name": "Shop"}
    sent = await client.post(path, json=received("wamid.dt-2", place), headers=secret)
    assert sent.status_code == 200
    while await ingest_once(worker):
        pass
    chat = await _chat(client, owner, number["id"])
    assert chat["name"] == "Sana"
    last = await _last(client, owner, chat["id"])
    assert last["kind"] == "location" and last["body"] == "Shop\n28.6,77.2"
    await _reply(client, owner, chat["id"], "doubletick-reply")
    assert await send_once(worker)
    body = bsp_http[-1]["json_body"]
    assert bsp_http[-1]["url"] == "https://public.doubletick.io/whatsapp/message/text"
    assert body["content"] == {"text": "Hello from Janus"} and body["to"] == "919833300004"
    update = {
        "messageId": body["messageId"],
        "to": "919833300004",
        "wabaNumber": "+919876500004",
        "status": "DELIVERED",
        "statusTimestamp": moment,
    }
    assert (await client.post(path, json=update, headers=secret)).status_code == 200
    assert await ingest_once(worker)
    assert (await _last(client, owner, chat["id"]))["status"] == "delivered"


async def test_aisensy_number(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    graph: dict[str, Any],
    bsp_http: list[dict[str, Any]],
    worker: async_sessionmaker[AsyncSession],
) -> None:
    """AiSensy's Project API has no public reference; this holds Janus to the shapes it was
    built for."""
    owner = await signup(client, mailbox)
    secret = "aisensy-shared-secret"
    made = await _connect(
        client,
        owner,
        {
            "provider": "aisensy",
            "apiKey": "aisensy-password",
            "phone": "9876500005",
            "appId": "project-1",
            "webhookSecret": secret,
        },
    )
    assert made.status_code == 201, made.text
    number = made.json()
    path = httpx.URL(number["callbackUrl"]).path

    async def event(topic: str, message: dict[str, Any], key: str = secret) -> int:
        body = json.dumps(
            {"topic": topic, "created_at": int(time() * 1000), "data": {"message": message}}
        ).encode()
        signature = hmac.new(key.encode(), body, hashlib.sha256).hexdigest()
        answer = await client.post(path, content=body, headers={"X-AiSensy-Signature": signature})
        return answer.status_code

    hello = {
        "messageId": "wamid.ai-in",
        "phone_number": "919833300005",
        "userName": "Dev",
        "message_type": "TEXT",
        "message_content": {"text": "Demo please"},
    }
    assert await event("message.sender.user", hello, "wrong") == 401
    assert await event("message.sender.user", hello) == 200
    assert await ingest_once(worker)
    chat = await _chat(client, owner, number["id"])
    assert chat["name"] == "Dev" and chat["lastMessageBody"] == "Demo please"
    await _reply(client, owner, chat["id"], "aisensy-reply")
    assert await send_once(worker)
    assert bsp_http[-1]["url"].endswith("/project/project-1/messages")
    assert bsp_http[-1]["headers"]["X-AiSensy-Project-API-Pwd"] == "aisensy-password"
    update = {"messageId": "wamid.aisensy-1", "status": "READ"}
    assert await event("message.status.updated", update) == 200
    assert await ingest_once(worker)
    assert (await _last(client, owner, chat["id"]))["status"] == "read"
