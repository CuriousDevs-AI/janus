"""Meta plugins: Lead Ads (connect, Pages and forms, leadgen webhooks, backfill), Messenger and
Instagram Direct as chat channels, and the Embedded Signup coexistence check.

Meta's Graph API is answered locally (httpx.MockTransport); webhooks are signed with the app
secret exactly as Meta signs them (X-Hub-Signature-256 over the raw body)."""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.plugins import setup
from janus_api.plugins.providers import meta_graph, meta_leads
from janus_api.whatsapp.worker import run_once as send_once
from janus_api.worker.service import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, signup

APP_SECRET = "meta-app-secret-for-tests"
VERIFY = "verify-token-for-tests"
PAGE = "1111111111"
OTHER_PAGE = "2222222222"
IG = "17841400000000001"


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def drain(worker: async_sessionmaker[AsyncSession]) -> None:
    while await run_once(worker):
        pass


@pytest.fixture
def meta_app(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    for key, value in {
        "meta_app_id": "4242",
        "meta_app_secret": SecretStr(APP_SECRET),
        "meta_webhook_verify_token": SecretStr(VERIFY),
        "meta_login_config_id": "9001",
        "meta_messaging_config_id": "9002",
        "meta_es_config_id": "9003",
        "meta_graph_version": "v27.0",
        "meta_human_agent": False,
    }.items():
        monkeypatch.setattr(settings, key, value)


class Graph:
    """A small stand-in for graph.facebook.com: answers by path, records every request."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.leads: dict[str, dict[str, Any]] = {}
        self.form_leads: dict[str, list[dict[str, Any]]] = {}
        self.refuse_lead: dict[str, dict[str, Any]] = {}
        self.sent: list[dict[str, Any]] = []
        self.token_type = "SYSTEM_USER"

    def paths(self, method: str | None = None) -> list[str]:
        return [
            r.url.path.removeprefix("/v27.0/")
            for r in self.calls
            if method is None or r.method == method
        ]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path.removeprefix("/v27.0/")
        query = dict(request.url.params)
        if request.headers.get("authorization"):
            token = request.headers["authorization"].removeprefix("Bearer ")
            # Every call with a token carries the proof (Require App Secret).
            assert query.get("appsecret_proof") == meta_graph.proof(token)
            assert "access_token" not in query
        if path == "oauth/access_token":
            if query.get("grant_type") == "fb_exchange_token":
                return httpx.Response(
                    200, json={"access_token": "long-user-token", "expires_in": 5183944}
                )
            assert query["code"] == "code-from-facebook-0001"
            assert query["redirect_uri"].endswith("/plugins/meta/callback")
            return httpx.Response(200, json={"access_token": "business-token"})
        if path == "debug_token":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "is_valid": True,
                        "type": self.token_type,
                        "user_id": "77001",
                        "expires_at": 0
                        if self.token_type == "SYSTEM_USER"
                        else int(time.time()) + 86400 * 59,
                        "scopes": ["leads_retrieval", "pages_manage_metadata", "pages_show_list"],
                    }
                },
            )
        if path == "me":
            return httpx.Response(200, json={"id": "77001", "name": "Asha Traders"})
        if path == "me/accounts":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": PAGE,
                            "name": "Asha Traders Delhi",
                            "access_token": "page-token-1",
                            "tasks": ["ADVERTISE", "ANALYZE", "MODERATE", "MESSAGING"],
                            "instagram_business_account": {"id": IG, "username": "ashatraders"},
                        },
                        {
                            "id": OTHER_PAGE,
                            "name": "Fan page",
                            "access_token": "page-token-2",
                            "tasks": ["ANALYZE"],
                        },
                    ],
                    "paging": {"cursors": {"after": "x"}},
                },
            )
        if path == f"{PAGE}/leadgen_forms":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "501", "name": "Diwali offer", "status": "ACTIVE"},
                        {"id": "502", "name": "Franchise enquiry", "status": "ACTIVE"},
                    ]
                },
            )
        if path.endswith("/subscribed_apps"):
            return httpx.Response(200, json={"success": True})
        if path.endswith("/leads"):
            form = path.split("/")[0]
            filtering = json.loads(query["filtering"])
            assert filtering[0]["field"] == "time_created"
            assert filtering[0]["operator"] == "GREATER_THAN"
            assert filtering[0]["value"] >= int(time.time()) - 90 * 86400
            return httpx.Response(200, json={"data": self.form_leads.get(form, [])})
        if path.endswith("/messages") and request.method == "POST":
            body = json.loads(request.content)
            self.sent.append(body)
            return httpx.Response(
                200,
                json={
                    "recipient_id": body["recipient"]["id"],
                    "message_id": f"m_out_{len(self.sent)}",
                },
            )
        if path in self.refuse_lead:
            return httpx.Response(400, json={"error": self.refuse_lead[path]})
        if path in self.leads:
            return httpx.Response(200, json=self.leads[path])
        if path.isdigit() and query.get("fields", "").startswith("first_name"):
            return httpx.Response(200, json={"first_name": "Ravi", "last_name": "Kumar"})
        if path.isdigit() and query.get("fields", "").startswith("name,username"):
            return httpx.Response(200, json={"name": "Neha", "username": "neha.designs"})
        return httpx.Response(404, json={"error": {"code": 100, "message": "Unknown path"}})


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> Graph:
    fake = Graph()
    monkeypatch.setattr(meta_graph, "transport", httpx.MockTransport(fake.handler))
    return fake


def signed(body: bytes, secret: str = APP_SECRET) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": "sha256="
        + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
    }


async def deliver(client: httpx.AsyncClient, payload: dict[str, Any]) -> httpx.Response:
    body = json.dumps(payload).encode()
    return await client.post("/v1/ingest/meta", content=body, headers=signed(body))


def lead(lead_id: str, form: str, phone: str, name: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": lead_id,
        "created_time": "2026-11-29T08:49:14+0000",
        "form_id": form,
        "ad_id": "6001",
        "ad_name": "Diwali carousel",
        "campaign_id": "7001",
        "campaign_name": "Diwali Delhi",
        "is_organic": False,
        "platform": "ig",
        "field_data": [
            {"name": "full_name", "values": [name]},
            {"name": "phone_number", "values": [phone]},
            {"name": "email", "values": [f"{lead_id}@example.in"]},
            {"name": "city", "values": ["Delhi"]},
            *[{"name": k, "values": [v]} for k, v in extra.items()],
        ],
    }


def leadgen(lead_id: str, form: str, page: str = PAGE) -> dict[str, Any]:
    return {
        "object": "page",
        "entry": [
            {
                "id": page,
                "time": int(time.time()),
                "changes": [
                    {
                        "field": "leadgen",
                        "value": {
                            "leadgen_id": lead_id,
                            "page_id": page,
                            "form_id": form,
                            "adgroup_id": "6001",
                            "ad_id": "6001",
                            "created_time": int(time.time()),
                        },
                    }
                ],
            }
        ],
    }


async def sign_in(client: httpx.AsyncClient, owner: Account, purpose: str) -> dict[str, Any]:
    started = await client.post(
        "/v1/plugins/meta/login", headers=owner.headers, json={"purpose": purpose}
    )
    assert started.status_code == 200, started.text
    url = urlsplit(started.json()["url"])
    query = parse_qs(url.query)
    assert url.netloc == "www.facebook.com" and url.path == "/v27.0/dialog/oauth"
    assert query["config_id"] == ["9001" if purpose == "leads" else "9002"]
    assert query["response_type"] == ["code"] and query["override_default_response_type"] == [
        "true"
    ]
    finished = await client.post(
        "/v1/plugins/meta/finish",
        headers=owner.headers,
        json={"code": "code-from-facebook-0001", "state": query["state"][0]},
    )
    assert finished.status_code == 200, finished.text
    return dict(finished.json())


async def leads_with_contacts(admin_engine: AsyncEngine) -> list[Any]:
    async with admin_engine.connect() as db:
        return list(
            (
                await db.execute(
                    text(
                        "SELECT l.source, l.requirement, l.campaign, c.name, c.phone_e164, c.email "
                        "FROM leads l JOIN contacts c ON c.id = l.contact_id ORDER BY l.id"
                    )
                )
            ).all()
        )


# ── Catalogue and webhook basics ─────────────────────────────────────────────────────────────


async def test_meta_plugins_wait_for_approval_honestly(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    settings = get_settings()
    for key in (
        "meta_app_id",
        "meta_login_config_id",
        "meta_messaging_config_id",
        "meta_es_config_id",
    ):
        monkeypatch.setattr(settings, key, "")
    monkeypatch.setattr(settings, "meta_app_secret", SecretStr(""))
    catalog = (await client.get("/v1/plugins/catalog", headers=owner.headers)).json()
    by_key = {p["key"]: p for c in catalog for p in c["plugins"]}
    for key in ("meta_lead_ads", "messenger", "instagram_dm"):
        assert by_key[key]["availability"] == "needs_approval", key
        assert "being approved by Meta" in by_key[key]["availabilityNote"]
        assert not any(m["available"] for m in by_key[key]["methods"])
    refused = await client.post(
        "/v1/plugins/meta/login", headers=owner.headers, json={"purpose": "leads"}
    )
    assert refused.status_code == 422
    status = (await client.get("/v1/plugins/meta/status", headers=owner.headers)).json()
    assert status["leads"] is False and "approved by Meta" in status["reason"]


async def test_meta_plugins_open_once_the_app_is_set_up(
    client: httpx.AsyncClient, mailbox: Mailbox, meta_app: None
) -> None:
    owner = await signup(client, mailbox)
    catalog = (await client.get("/v1/plugins/catalog", headers=owner.headers)).json()
    by_key = {p["key"]: p for c in catalog for p in c["plugins"]}
    for key in ("meta_lead_ads", "messenger", "instagram_dm"):
        assert by_key[key]["availability"] == "available", key
    # Never a pasted webhook: the generic connect refuses it.
    refused = await client.post(
        "/v1/plugins/connections",
        headers=owner.headers,
        json={"plugin": "meta_lead_ads", "label": "x"},
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "use_meta_login"
    status = (await client.get("/v1/plugins/meta/status", headers=owner.headers)).json()
    assert status["leads"] and status["messaging"] and status["graphVersion"] == "v27.0"
    assert "leads_retrieval" in status["permissions"]["leads"]


async def test_webhook_verification_and_signature(
    client: httpx.AsyncClient, meta_app: None
) -> None:
    challenge = {"hub.mode": "subscribe", "hub.challenge": "1158201444", "hub.verify_token": VERIFY}
    ok = await client.get("/v1/ingest/meta", params=challenge)
    assert ok.status_code == 200 and ok.text == "1158201444"
    wrong = await client.get("/v1/ingest/meta", params={**challenge, "hub.verify_token": "nope"})
    assert wrong.status_code == 403
    body = json.dumps(leadgen("900", "501")).encode()
    forged = await client.post(
        "/v1/ingest/meta", content=body, headers=signed(body, "other-secret")
    )
    assert forged.status_code == 401
    unsigned = await client.post(
        "/v1/ingest/meta", content=body, headers={"Content-Type": "application/json"}
    )
    assert unsigned.status_code == 401
    # Signed but for a Page nobody connected: accepted (Meta must not retry) and dropped.
    assert (await deliver(client, leadgen("900", "501"))).status_code == 200


async def test_login_state_belongs_to_the_person_who_started(
    client: httpx.AsyncClient, mailbox: Mailbox, meta_app: None, graph: Graph
) -> None:
    owner = await signup(client, mailbox)
    other = await signup(client, mailbox, "second@example.com")
    started = await client.post(
        "/v1/plugins/meta/login", headers=owner.headers, json={"purpose": "leads"}
    )
    state = parse_qs(urlsplit(started.json()["url"]).query)["state"][0]
    stolen = await client.post(
        "/v1/plugins/meta/finish",
        headers=other.headers,
        json={"code": "code-from-facebook-0001", "state": state},
    )
    assert stolen.status_code == 400 and stolen.json()["error"]["code"] == "invalid_state"
    tampered = await client.post(
        "/v1/plugins/meta/finish",
        headers=owner.headers,
        json={"code": "code-from-facebook-0001", "state": state[:-3] + "AAA"},
    )
    assert tampered.status_code == 400
    assert graph.paths() == []  # Nothing reached Meta.


# ── Lead Ads ────────────────────────────────────────────────────────────────────────────────


async def test_lead_ads_connect_pick_backfill_webhook_and_dedupe(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    graph: Graph,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    finished = await sign_in(client, owner, "leads")
    connection_id = finished["connectionId"]
    pages = {p["pageId"]: p for p in finished["pages"]}
    assert pages[PAGE]["canLeads"] and not pages[OTHER_PAGE]["canLeads"]
    assert pages[PAGE]["instagram"] == "@ashatraders"
    assert not pages[PAGE]["leads"]  # Nothing comes in until the admin picks.

    # The token is kept encrypted; a system-user token has no expiry.
    async with admin_engine.connect() as db:
        stored = (
            await db.execute(
                text(
                    "SELECT credentials_encrypted, token_expires_at, label FROM plugin_connections"
                    " WHERE id = :i"
                ),
                {"i": int(connection_id)},
            )
        ).one()
    assert "business-token" not in stored.credentials_encrypted
    assert stored.token_expires_at is None and stored.label == "Facebook – Asha Traders"

    # A Page the person cannot advertise on cannot send leads.
    refused = await client.put(
        f"/v1/plugins/meta/connections/{connection_id}/pages",
        headers=owner.headers,
        json={"pages": [{"pageId": OTHER_PAGE, "leads": True}]},
    )
    assert refused.status_code == 422 and "Advertise" in refused.json()["error"]["message"]

    # Pick the Delhi Page (all forms): subscribed for leadgen, last 90 days brought in.
    graph.form_leads["501"] = [lead("8001", "501", "98100 12345", "Priya Sharma", budget="5 lakh")]
    saved = await client.put(
        f"/v1/plugins/meta/connections/{connection_id}/pages",
        headers=owner.headers,
        json={"pages": [{"pageId": PAGE, "leads": True}]},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["backfill"]["received"] == 1
    subscribe = next(r for r in graph.calls if r.url.path.endswith(f"{PAGE}/subscribed_apps"))
    assert subscribe.method == "POST" and subscribe.url.params["subscribed_fields"] == "leadgen"
    assert subscribe.headers["authorization"] == "Bearer page-token-1"
    page = next(p for p in saved.json()["pages"] if p["pageId"] == PAGE)
    assert page["leads"] and {f["name"] for f in page["forms"]} == {
        "Diwali offer",
        "Franchise enquiry",
    }

    # Webhooks: a new lead, and the backfilled one again (Meta retries): one lead each.
    graph.leads["8002"] = lead("8002", "502", "+91 99999 00000", "Rahul Verma")
    assert (await deliver(client, leadgen("8002", "502"))).status_code == 200
    assert (await deliver(client, leadgen("8002", "502"))).status_code == 200
    assert (await deliver(client, leadgen("8001", "501"))).status_code == 200
    await drain(worker)
    rows = await leads_with_contacts(admin_engine)
    assert len(rows) == 2
    by_name = {r.name: r for r in rows}
    priya = by_name["Priya Sharma"]
    assert priya.source == "meta_lead_ads" and priya.phone_e164 == "+919810012345"
    assert priya.email == "8001@example.in" and priya.campaign == "Diwali Delhi"
    assert "City: Delhi" in priya.requirement and "Budget: 5 lakh" in priya.requirement
    assert "form Diwali offer" in priya.requirement
    assert by_name["Rahul Verma"].phone_e164 == "+919999900000"
    # The webhook lead was read with the Page token, once.
    reads = [r for r in graph.calls if r.url.path.endswith("/8002")]
    assert len(reads) == 1 and reads[0].headers["authorization"] == "Bearer page-token-1"

    # Backfill again: nothing new (each form is done; leads are kept once).
    again = await client.post(
        f"/v1/plugins/meta/connections/{connection_id}/backfill", headers=owner.headers
    )
    assert again.status_code == 200 and again.json()["received"] == 0

    # A route that takes only the Diwali form: a franchise enquiry is kept but not routed.
    route = next(
        r
        for r in (await client.get("/v1/plugins/routes", headers=owner.headers)).json()
        if r["connectionId"] == connection_id
    )
    patched = await client.patch(
        f"/v1/plugins/routes/{route['id']}",
        headers=owner.headers,
        json={"filter": [{"field": "form_name", "values": ["Diwali offer"]}]},
    )
    assert patched.status_code == 200, patched.text
    graph.leads["8003"] = lead("8003", "502", "9811122233", "Not Routed")
    graph.leads["8004"] = lead("8004", "501", "9811122244", "Routed Diwali")
    await deliver(client, leadgen("8003", "502"))
    await deliver(client, leadgen("8004", "501"))
    await drain(worker)
    names = {r.name for r in await leads_with_contacts(admin_engine)}
    assert "Routed Diwali" in names and "Not Routed" not in names

    # The sync log shows it all, in words.
    log = (
        await client.get(f"/v1/plugins/connections/{connection_id}/events", headers=owner.headers)
    ).json()
    assert any(e["result"] == "not_routed" for e in log)


async def test_lost_lead_access_and_expired_sign_in_need_attention(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    graph: Graph,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    graph.token_type = "USER"
    finished = await sign_in(client, owner, "leads")
    connection_id = finished["connectionId"]
    # A person's token is swapped for the long-lived one, which expires (shown in Plugins).
    assert any(r.url.params.get("grant_type") == "fb_exchange_token" for r in graph.calls)
    connection = (
        await client.get(f"/v1/plugins/connections/{connection_id}", headers=owner.headers)
    ).json()
    assert connection["tokenExpiresAt"] is not None
    await client.put(
        f"/v1/plugins/meta/connections/{connection_id}/pages",
        headers=owner.headers,
        json={"pages": [{"pageId": PAGE, "leads": True, "formIds": ["501"]}], "backfill": False},
    )
    # A form that was not picked is ignored at the door.
    await deliver(client, leadgen("8100", "502"))
    # The Page took Janus out of Leads Access: Meta answers with a permission error.
    graph.refuse_lead["8101"] = {
        "code": 200,
        "message": "Permissions error",
        "type": "OAuthException",
    }
    await deliver(client, leadgen("8101", "501"))
    await drain(worker)
    assert await leads_with_contacts(admin_engine) == []
    log = (
        await client.get(f"/v1/plugins/connections/{connection_id}/events", headers=owner.headers)
    ).json()
    assert len(log) == 1 and log[0]["status"] == "failed"
    assert "Leads access" in log[0]["summary"]
    connection = (
        await client.get(f"/v1/plugins/connections/{connection_id}", headers=owner.headers)
    ).json()
    assert connection["health"] == "needs_attention" and "lead access" in connection["lastError"]

    # Signed out of Facebook (code 190): plain words too.
    graph.refuse_lead["8102"] = {
        "code": 190,
        "error_subcode": 463,
        "message": "expired",
        "type": "OAuthException",
    }
    await deliver(client, leadgen("8102", "501"))
    await drain(worker)
    connection = (
        await client.get(f"/v1/plugins/connections/{connection_id}", headers=owner.headers)
    ).json()
    assert "connect meta again" in connection["lastError"].lower()

    # Reconnecting is the Facebook button (same account renewed, not a second one).
    refused = await client.post(
        f"/v1/plugins/connections/{connection_id}/reconnect", headers=owner.headers
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "use_meta_login"
    again = await sign_in(client, owner, "leads")
    assert again["connectionId"] == connection_id
    connection = (
        await client.get(f"/v1/plugins/connections/{connection_id}", headers=owner.headers)
    ).json()
    assert connection["status"] == "connected"


async def test_a_page_can_feed_two_companies_and_disconnect_keeps_the_other(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    graph: Graph,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    first = await signup(client, mailbox)
    second = await signup(client, mailbox, "group@example.com")
    ids = []
    for owner in (first, second):
        made = await sign_in(client, owner, "leads")
        ids.append(made["connectionId"])
        await client.put(
            f"/v1/plugins/meta/connections/{made['connectionId']}/pages",
            headers=owner.headers,
            json={"pages": [{"pageId": PAGE, "leads": True}], "backfill": False},
        )
    graph.leads["8200"] = lead("8200", "501", "9822233344", "Both Companies")
    await deliver(client, leadgen("8200", "501"))
    await drain(worker)
    async with admin_engine.connect() as db:
        tenants = (await db.execute(text("SELECT DISTINCT tenant_id FROM leads"))).all()
    assert len(tenants) == 2
    # The first company disconnects: Meta's subscription stays (the second still needs it).
    graph.calls.clear()
    gone = await client.post(f"/v1/plugins/connections/{ids[0]}/disconnect", headers=first.headers)
    assert gone.status_code == 204, gone.text
    resubscribed = [r for r in graph.calls if r.url.path.endswith(f"{PAGE}/subscribed_apps")]
    assert resubscribed and all(r.method == "POST" for r in resubscribed)
    # The second disconnects: now Janus stops listening to the Page.
    graph.calls.clear()
    await client.post(f"/v1/plugins/connections/{ids[1]}/disconnect", headers=second.headers)
    assert [r.method for r in graph.calls if r.url.path.endswith(f"{PAGE}/subscribed_apps")] == [
        "DELETE"
    ]


# ── Messenger and Instagram Direct ───────────────────────────────────────────────────────────


def messenger_message(sender: str, mid: str, text_: str, page: str = PAGE) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    return {
        "object": "page",
        "entry": [
            {
                "id": page,
                "time": now_ms,
                "messaging": [
                    {
                        "sender": {"id": sender},
                        "recipient": {"id": page},
                        "timestamp": now_ms,
                        "message": {"mid": mid, "text": text_},
                    }
                ],
            }
        ],
    }


async def conversations(client: httpx.AsyncClient, owner: Account) -> list[dict[str, Any]]:
    response = await client.get("/v1/whatsapp/conversations", headers=owner.headers)
    assert response.status_code == 200, response.text
    return list(response.json())


async def test_messenger_chats_become_leads_and_replies_respect_the_window(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    graph: Graph,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    finished = await sign_in(client, owner, "messenger")
    made = {c["name"]: c for c in finished["channels"]}
    assert made["Asha Traders Delhi"]["ok"], made
    assert not made["Fan page"]["ok"] and "Moderate" in made["Fan page"]["detail"]
    subscribe = next(r for r in graph.calls if r.url.path.endswith(f"{PAGE}/subscribed_apps"))
    assert "messages" in subscribe.url.params["subscribed_fields"].split(",")
    assert "leadgen" not in subscribe.url.params["subscribed_fields"]

    # A customer writes; Meta retries the same delivery: one chat, one lead, one message.
    payload = messenger_message("6100000000000001", "m_in_1", "Is the 2BHK still available?")
    assert (await deliver(client, payload)).status_code == 200
    assert (await deliver(client, payload)).status_code == 200
    await drain(worker)
    chats = await conversations(client, owner)
    assert len(chats) == 1
    chat = chats[0]
    assert chat["channel"] == "messenger" and chat["name"] == "Ravi Kumar"
    assert chat["replyWindowEndsAt"] is not None and chat["extendedWindowEndsAt"] is None
    rows = await leads_with_contacts(admin_engine)
    assert [(r.source, r.name, r.phone_e164) for r in rows] == [("messenger", "Ravi Kumar", None)]

    # A second message joins the same chat and lead.
    await deliver(client, messenger_message("6100000000000001", "m_in_2", "Price please"))
    await drain(worker)
    assert len(await conversations(client, owner)) == 1
    assert len(await leads_with_contacts(admin_engine)) == 1

    # Reply inside 24 hours: sent with messaging_type RESPONSE from the Page.
    reply = await client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "ms-reply-1"},
        json={"kind": "text", "body": "Yes, it is. Visit on Saturday?"},
    )
    assert reply.status_code == 202, reply.text
    assert await send_once(worker)
    assert graph.sent[-1] == {
        "recipient": {"id": "6100000000000001"},
        "messaging_type": "RESPONSE",
        "message": {"text": "Yes, it is. Visit on Saturday?"},
    }
    assert graph.paths("POST")[-1] == f"{PAGE}/messages"
    # Templates and files are not offered on Messenger.
    assert (
        await client.post(
            f"/v1/whatsapp/conversations/{chat['id']}/messages",
            headers={**owner.headers, "Idempotency-Key": "ms-template"},
            json={"kind": "template", "templateName": "x", "language": "en", "parameters": []},
        )
    ).status_code == 422

    # Two days later: outside the 24-hour window, refused in plain words.
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "UPDATE whatsapp_conversations"
                " SET last_inbound_at = last_inbound_at - interval '2 days'"
            ),
        )
    late = await client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "ms-late"},
        json={"kind": "text", "body": "Still interested?"},
    )
    assert late.status_code == 422 and late.json()["error"]["code"] == "meta_window_closed"
    assert "24 hours" in late.json()["error"]["message"]
    # With Meta's Human Agent approval, a person may reply for 7 days (tagged HUMAN_AGENT).
    monkeypatch.setattr(get_settings(), "meta_human_agent", True)
    assert (await conversations(client, owner))[0]["extendedWindowEndsAt"] is not None
    tagged = await client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "ms-human"},
        json={"kind": "text", "body": "Following up personally."},
    )
    assert tagged.status_code == 202, tagged.text
    assert await send_once(worker)
    assert (
        graph.sent[-1]["messaging_type"] == "MESSAGE_TAG" and graph.sent[-1]["tag"] == "HUMAN_AGENT"
    )

    # A reply typed in the Page inbox (echo from another app) shows as the team's.
    echo = messenger_message(PAGE, "m_echo_1", "Sent from the Page inbox")
    item = echo["entry"][0]["messaging"][0]
    item["sender"], item["recipient"] = {"id": PAGE}, {"id": "6100000000000001"}
    item["message"]["is_echo"] = True
    item["message"]["app_id"] = 26390203743090
    await deliver(client, echo)
    await drain(worker)
    messages = (
        await client.get(f"/v1/whatsapp/conversations/{chat['id']}/messages", headers=owner.headers)
    ).json()
    bodies = [m["body"] for m in (messages["items"] if isinstance(messages, dict) else messages)]
    assert "Sent from the Page inbox" in bodies

    # Starting a new Messenger chat from Janus is not possible (the customer writes first).
    numbers = (await client.get("/v1/whatsapp/numbers", headers=owner.headers)).json()
    assert {n["channel"] for n in numbers} == {"messenger"}
    assert numbers[0]["isDefault"] is False


async def test_instagram_dms_arrive_as_chats(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    graph: Graph,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    finished = await sign_in(client, owner, "instagram")
    assert [c["name"] for c in finished["channels"] if c["ok"]] == ["@ashatraders"]
    now_ms = int(time.time() * 1000)
    payload = {
        "object": "instagram",
        "entry": [
            {
                "id": IG,
                "time": now_ms,
                "messaging": [
                    {
                        "sender": {"id": "990011223344"},
                        "recipient": {"id": IG},
                        "timestamp": now_ms,
                        "message": {
                            "mid": "aWdfZAG1faXRlbToxOk",
                            "text": "Do you ship to Pune?",
                            "attachments": [
                                {
                                    "type": "image",
                                    "payload": {"url": "https://lookaside.fbsbx.com/x"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    assert (await deliver(client, payload)).status_code == 200
    await drain(worker)
    chats = await conversations(client, owner)
    assert len(chats) == 1 and chats[0]["channel"] == "instagram" and chats[0]["name"] == "Neha"
    assert "Photo" in (chats[0]["lastMessageBody"] or "")
    rows = await leads_with_contacts(admin_engine)
    assert [r.source for r in rows] == ["instagram_dm"]
    # The same Instagram account cannot be taken by another company.
    other = await signup(client, mailbox, "rival@example.com")
    clash = await sign_in(client, other, "instagram")
    assert not clash["channels"][0]["ok"] and "another company" in clash["channels"][0]["detail"]


# ── WhatsApp Embedded Signup (coexistence) ───────────────────────────────────────────────────


async def test_embedded_signup_trusts_meta_on_coexistence(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    monkeypatch: pytest.MonkeyPatch,
    admin_engine: AsyncEngine,
) -> None:
    from janus_api.whatsapp import meta

    calls: list[tuple[str, str]] = []

    async def fake(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        calls.append((method, path))
        params = kwargs.get("params") or {}
        if params.get("fields") == "is_on_biz_app,platform_type":
            return {"is_on_biz_app": True, "platform_type": "CLOUD_API"}
        if path.endswith("/register"):
            raise ApiError("meta_133016", "Too many", 422)
        if path.endswith("/subscribed_apps"):
            return {"success": True}
        return {"display_phone_number": "+91 98765 44444", "verified_name": "Shop"}

    async def exchange(app_id: str, secret: str, code: str) -> str:
        assert secret == APP_SECRET
        return "business-token"

    monkeypatch.setattr(meta, "request", fake)
    monkeypatch.setattr(meta, "exchange_code", exchange)
    owner = await signup(client, mailbox)
    config = (await client.get("/v1/whatsapp/embedded-signup", headers=owner.headers)).json()
    assert config["enabled"] and any("2 WhatsApp numbers" in line for line in config["limits"])
    # The session event did not say coexistence, but Meta's number does: never re-registered.
    made = await client.post(
        "/v1/whatsapp/embedded-signup",
        headers=owner.headers,
        json={
            "code": "one-time-code-xyz",
            "wabaId": "105554400",
            "phoneNumberId": "104440000",
            "label": "Shop",
        },
    )
    assert made.status_code == 201, made.text
    assert not any(path.endswith("/register") for _, path in calls)

    # Meta's answer on a template names only the WhatsApp Business Account: it reaches the
    # company whose number is on it, and no other account's news does.
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO message_templates (tenant_id, name, channel, language, status, "
                "created_by) SELECT tenant_id, 'diwali_offer', 'whatsapp', 'en', 'submitted', 1 "
                "FROM whatsapp_connections LIMIT 1"
            )
        )

    async def news(waba: str, event: str) -> str:
        value = {
            "event": event,
            "message_template_id": 1,
            "message_template_name": "diwali_offer",
            "message_template_language": "en",
            "reason": "NONE",
        }
        change = {"field": "message_template_status_update", "value": value}
        answer = await deliver(
            client,
            {
                "object": "whatsapp_business_account",
                "entry": [{"id": waba, "time": 1, "changes": [change]}],
            },
        )
        assert answer.status_code == 200, answer.text
        async with admin_engine.connect() as db:
            row = (
                await db.execute(text("SELECT status, rejection_reason FROM message_templates"))
            ).one()
        assert row.rejection_reason is None
        return str(row.status)

    assert await news("999999999", "APPROVED") == "submitted"
    assert await news("105554400", "IN_APPEAL") == "pending_review"
    assert await news("105554400", "APPROVED") == "approved"

    # A number that is not on the app, past Meta's registration limit: plain words.
    async def not_on_app(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        if (kwargs.get("params") or {}).get("fields") == "is_on_biz_app,platform_type":
            return {"is_on_biz_app": False}
        return await fake(method, path, token, **kwargs)

    monkeypatch.setattr(meta, "request", not_on_app)
    limited = await client.post(
        "/v1/whatsapp/embedded-signup",
        headers=owner.headers,
        json={"code": "one-time-code-abc", "wabaId": "105554400", "phoneNumberId": "104450000"},
    )
    assert limited.status_code == 422 and "72 hours" in limited.json()["error"]["message"]


# ── What Meta asks of an app before it goes live ─────────────────────────────────────────────


def signed_request(user_id: str, secret: str = APP_SECRET) -> dict[str, str]:
    def encode(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    payload = encode(json.dumps({"algorithm": "HMAC-SHA256", "user_id": user_id}).encode())
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return {"signed_request": f"{encode(signature)}.{payload}"}


async def account_rows(admin_engine: AsyncEngine) -> list[Any]:
    async with admin_engine.connect() as db:
        return list(
            (
                await db.execute(
                    text(
                        "SELECT plugin, status, config, credentials_encrypted, label "
                        "FROM plugin_connections ORDER BY id"
                    )
                )
            ).all()
        )


async def test_removing_janus_from_facebook_forgets_the_sign_in(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    graph: Graph,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    await sign_in(client, owner, "leads")
    await sign_in(client, owner, "messenger")
    before = await account_rows(admin_engine)
    assert {r.config["meta_user_id"] for r in before} == {"77001"}

    url = "/v1/ingest/meta/deauthorize"
    forged = await client.post(url, data=signed_request("77001", "another-secret"))
    assert forged.status_code == 401
    assert (await client.post(url, data={"signed_request": "x"})).status_code == 401
    assert (await client.post(url, data=signed_request("99999"))).status_code == 200
    assert [r.status for r in await account_rows(admin_engine)] == [r.status for r in before]

    assert (await client.post(url, data=signed_request("77001"))).status_code == 200
    rows = await account_rows(admin_engine)
    assert {r.status for r in rows} == {"needs_attention"}
    assert all(r.credentials_encrypted is None for r in rows)
    listed = (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    assert all("Connect Meta again" in c["healthReason"] for c in listed), listed
    # Signing in again puts it right.
    await sign_in(client, owner, "messenger")
    listed = (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    assert {c["plugin"]: c["health"] for c in listed}["messenger"] == "connected", listed


async def test_data_deletion_erases_the_person_and_can_be_checked(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    graph: Graph,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    await sign_in(client, owner, "leads")
    answer = await client.post("/v1/ingest/meta/data-deletion", data=signed_request("77001"))
    assert answer.status_code == 200, answer.text
    code = answer.json()["confirmation_code"]
    assert code.isalnum() and answer.json()["url"].endswith(f"/data-deletion/{code}")
    (row,) = await account_rows(admin_engine)
    assert row.status == "disconnected" and row.credentials_encrypted is None
    assert "77001" not in str(row.config) and row.label == "Meta Lead Ads"
    async with admin_engine.connect() as db:
        assert (await db.execute(text("SELECT count(*) FROM meta_pages"))).scalar_one() == 0
    status = await client.get(f"/v1/ingest/meta/data-deletion/{code}")
    assert status.status_code == 200 and "has been deleted" in status.text
    wrong = ("0" if code[-1] != "0" else "1").join([code[:-1], ""])
    assert (await client.get(f"/v1/ingest/meta/data-deletion/{wrong}")).status_code == 404


async def test_a_chat_channel_that_lost_its_permission_says_so(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    graph: Graph,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await sign_in(client, owner, "messenger")
    # The stand-in's token has only the lead permissions, so pages_messaging is missing.
    while await meta_leads.check_once(worker):
        pass
    (row,) = (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    assert row["health"] == "needs_attention" and "pages_messaging" in row["healthReason"]


async def test_setup_command_names_what_is_missing_and_never_a_value(
    meta_app: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "meta_es_config_id", "")
    callback = "https://api.janus.example/v1/ingest/meta"
    monkeypatch.setattr(settings, "public_api_url", "https://api.janus.example")
    asked: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"success": True})
        fields = [{"name": f, "version": "v27.0"} for f in setup.WEBHOOK_FIELDS["page"]]
        page = {"object": "page", "callback_url": callback, "active": True, "fields": fields}
        return httpx.Response(200, json={"data": [page]})

    monkeypatch.setattr(meta_graph, "transport", httpx.MockTransport(answer))
    assert await setup.run(register=True) == 1  # Instagram's and WhatsApp's are not set yet
    out = capsys.readouterr().out
    assert "JANUS_META_ES_CONFIG_ID" in out and f"{callback}/data-deletion" in out
    assert "Page (lead forms, Messenger) webhook: on" in out
    assert "Instagram (direct messages) webhook: not set up" in out
    assert APP_SECRET not in out and VERIFY not in out
    assert VERIFY not in str(asked[0].url) and VERIFY in asked[0].content.decode()


def test_setup_command_runs_on_its_own() -> None:
    """As typed on a server: a fresh process, where the import order is its own."""
    done = subprocess.run(
        [sys.executable, "-m", "janus_api.plugins.setup"],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "JANUS_META_APP_ID": ""},
    )
    assert done.returncode == 0, done.stderr
    assert (
        "Shopify and WooCommerce" in done.stdout and "/v1/ingest/meta/data-deletion" in done.stdout
    )


async def test_a_number_on_the_phone_shares_its_past_and_says_when_it_stops(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    """A number that stays on the WhatsApp Business app: found when Meta names only its account,
    asked for its contacts and chats within 24 hours, and its chats kept only for customers."""
    from janus_api.whatsapp import meta
    from janus_api.whatsapp.phone_app import sync_once

    asked: list[str] = []
    meta_down = True

    async def fake(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        if path.endswith("/phone_numbers"):
            return {
                "data": [
                    {"id": "104440001", "is_on_biz_app": False},
                    {"id": "104440002", "is_on_biz_app": True},
                ]
            }
        if path.endswith("/smb_app_data"):
            assert path == "104440002/smb_app_data" and token == "business-token"
            if meta_down:
                raise ApiError("meta_unknown_result", "No answer", 502)
            asked.append(kwargs["payload"]["sync_type"])
            return {"messaging_product": "whatsapp", "request_id": "r1"}
        assert not path.endswith("/register")
        return {"display_phone_number": "+91 98765 44444", "verified_name": "Shop"}

    async def exchange(app_id: str, secret: str, code: str) -> str:
        return "business-token"

    monkeypatch.setattr(meta, "request", fake)
    monkeypatch.setattr(meta, "exchange_code", exchange)
    owner = await signup(client, mailbox)
    customer = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "meera-lead"},
        json={"name": "Meera", "phone": "+919833300001", "source": "manual"},
    )
    assert customer.status_code == 201, customer.text
    made = await client.post(
        "/v1/whatsapp/embedded-signup",
        headers=owner.headers,
        json={"code": "one-time-code-xyz", "wabaId": "105554400", "coexistence": True},
    )
    assert made.status_code == 201, made.text
    assert made.json()["phoneNumberId"] == "104440002"
    assert made.json()["pastChats"] == "asking"

    async def number() -> dict[str, Any]:
        listed = await client.get("/v1/whatsapp/numbers", headers=owner.headers)
        assert listed.status_code == 200, listed.text
        row: dict[str, Any] = listed.json()[0]
        return row

    async def due() -> None:
        async with admin_engine.begin() as db:
            await db.execute(text("UPDATE whatsapp_connections SET phone_sync_at = now()"))

    # Meta does not answer: tried again later, then asked once for each, in order.
    assert await sync_once(worker)
    assert not await sync_once(worker) and asked == []
    meta_down = False
    await due()
    assert await sync_once(worker)
    assert asked == ["smb_app_state_sync", "history"]
    assert not await sync_once(worker)
    assert (await number())["pastChats"] == "importing"

    async def change(field: str, value: dict[str, Any], entry: str = "105554400") -> None:
        answer = await deliver(
            client,
            {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "id": entry,
                        "time": int(time.time()) + 5,
                        "changes": [{"field": field, "value": value}],
                    }
                ],
            },
        )
        assert answer.status_code == 200, answer.text

    about = {"display_phone_number": "919876544444", "phone_number_id": "104440002"}

    def said(ident: str, sender: str, words: str, ago: int, **extra: Any) -> dict[str, Any]:
        return {
            "id": ident,
            "from": sender,
            "timestamp": str(int(time.time()) - ago),
            "type": "text",
            "text": {"body": words},
            **extra,
        }

    async def history(progress: int, threads: list[dict[str, Any]]) -> None:
        piece = {"metadata": {"phase": 0, "chunk_order": 1, "progress": progress}}
        await change("history", {"metadata": about, "history": [{**piece, "threads": threads}]})

    photo = {"type": "media_placeholder", "text": None}
    chats = [
        {
            "id": "919833300001",
            "messages": [
                said("h1", "919833300001", "Do you have blue?", 9000),
                said("h2", "919876544444", "Yes", 8000, history_context={"status": "READ"}),
                said("h3", "919833300001", "", 7000, **photo),
            ],
        },
        {"id": "919833309999", "messages": [said("h9", "919833309999", "Dinner?", 100)]},
    ]
    await history(60, chats)
    await history(60, chats)  # Meta sends a piece twice: kept once.
    assert (await number())["pastChatsProgress"] == 60
    image = {"type": "image", "image": {"id": "77", "mime_type": "image/jpeg", "caption": "This"}}
    await history(
        100,
        [{"id": "919833300001", "messages": [said("h3", "919833300001", "", 7000, **image)]}],
    )
    assert (await number())["pastChats"] == "done"
    listed = (await client.get("/v1/whatsapp/conversations", headers=owner.headers)).json()
    assert [c["name"] for c in listed] == ["Meera"]  # Not the family chat.
    assert listed[0]["unreadCount"] == 0
    rows = (
        await client.get(
            f"/v1/whatsapp/conversations/{listed[0]['id']}/messages", headers=owner.headers
        )
    ).json()
    assert [(r["direction"], r["kind"], r["status"]) for r in rows] == [
        ("inbound", "text", "received"),
        ("outbound", "text", "read"),
        ("inbound", "image", "received"),
    ]
    async with admin_engine.connect() as db:
        assert await db.scalar(text("SELECT count(*) FROM leads")) == 1
        assert await db.scalar(text("SELECT count(*) FROM contacts")) == 1

    # The address book names a customer who has no name; nobody is added from it.
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE contacts SET name = ''"))
    book = [
        {
            "type": "contact",
            "action": "add",
            "contact": {"full_name": name, "phone_number": phone},
        }
        for name, phone in (("Meera Shah", "919833300001"), ("Mummy", "919833309999"))
    ]
    await change("smb_app_state_sync", {"metadata": about, "state_sync": book})
    async with admin_engine.connect() as db:
        assert (await db.scalars(text("SELECT name FROM contacts"))).all() == ["Meera Shah"]

    # Disconnected on the phone: the number says so, and sending is refused in plain words.
    # Partner events carry the partner's own id on the entry.
    info = {"waba_id": "105554400", "owner_business_id": "1"}
    other = {"event": "PARTNER_REMOVED", "waba_info": {**info, "waba_id": "999"}}
    await change("account_update", other, entry="2949")
    assert (await number())["attention"] == ""
    await change("account_update", {"event": "ACCOUNT_RESTRICTION", "restriction_info": []})
    row = await number()
    assert row["status"] == "connected" and "restricted" in row["attention"]
    await change("account_update", {"event": "ACCOUNT_OFFBOARDED"})
    assert (await number())["status"] == "available"
    await change("account_update", {"event": "ACCOUNT_RECONNECTED"})
    row = await number()
    assert row["status"] == "connected" and row["attention"] == ""
    async with admin_engine.connect() as db:
        assert await db.scalar(text("SELECT last_error FROM plugin_connections")) is None
    await change("account_update", {"event": "PARTNER_REMOVED", "waba_info": info}, entry="2949")
    row = await number()
    assert row["status"] == "available" and "Connect it again" in row["attention"]
    plugins = (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    assert "Connect it again" in json.dumps(plugins)
    refused = await client.post(
        f"/v1/whatsapp/conversations/{listed[0]['id']}/messages",
        headers={**owner.headers, "Idempotency-Key": "after-removal"},
        json={"kind": "text", "body": "Hello"},
    )
    assert refused.status_code == 409 and "Plugins" in refused.json()["error"]["message"]


async def test_meta_never_takes_the_request_for_past_chats(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    from janus_api.whatsapp import meta
    from janus_api.whatsapp.phone_app import sync_once

    async def fake(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        if path.endswith("/smb_app_data"):
            raise ApiError("meta_100", "Refused", 422)
        return {"display_phone_number": "+91 98765 44444", "is_on_biz_app": True}

    async def exchange(app_id: str, secret: str, code: str) -> str:
        return "business-token"

    monkeypatch.setattr(meta, "request", fake)
    monkeypatch.setattr(meta, "exchange_code", exchange)
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/whatsapp/embedded-signup",
        headers=owner.headers,
        json={"code": "one-time-code-xyz", "wabaId": "105554400", "phoneNumberId": "104440002"},
    )
    assert made.status_code == 201, made.text
    assert await sync_once(worker)
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "UPDATE whatsapp_connections SET phone_sync_at = now(), phone_sync = "
                "jsonb_set(phone_sync, '{since}', to_jsonb((now() - interval '25 hours')::text))"
            )
        )
    assert await sync_once(worker)
    assert not await sync_once(worker)
    row = (await client.get("/v1/whatsapp/numbers", headers=owner.headers)).json()[0]
    assert row["pastChats"] == "late" and "within 24 hours" in row["attention"]


async def test_a_customer_who_hides_their_number(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    """A WhatsApp username customer: a lead and a chat without a number, replies to their user id,
    the number saved when they share it, and the same customer after they change it."""
    from janus_api.whatsapp import meta

    sent: list[dict[str, Any]] = []

    async def fake(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        if path.endswith("/messages"):
            sent.append(kwargs["payload"])
            return {"messages": [{"id": f"wamid.out{len(sent)}"}]}
        return {"display_phone_number": "+91 98765 44444", "is_on_biz_app": False}

    async def exchange(app_id: str, secret: str, code: str) -> str:
        return "business-token"

    monkeypatch.setattr(meta, "request", fake)
    monkeypatch.setattr(meta, "exchange_code", exchange)
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/whatsapp/embedded-signup",
        headers=owner.headers,
        json={"code": "one-time-code-xyz", "wabaId": "105554400", "phoneNumberId": "104440002"},
    )
    assert made.status_code == 201, made.text
    clock = int(time.time()) - 600

    async def hook(field: str = "messages", **value: Any) -> None:
        nonlocal clock
        clock += 1
        for key in ("messages", "statuses", "message_echoes"):
            for item in value.get(key, []):
                item["timestamp"] = str(clock)
        value["metadata"] = {"phone_number_id": "104440002"}
        entry = {"id": "105554400", "changes": [{"field": field, "value": value}]}
        answer = await deliver(client, {"object": "whatsapp_business_account", "entry": [entry]})
        assert answer.status_code == 200, answer.text
        await drain(worker)

    def person(ident: str, **more: Any) -> dict[str, Any]:
        return {"profile": {"name": "Pablo", "username": "pablo.m"}, "user_id": ident, **more}

    def text_from(ident: str, mid: str, words: str, **more: Any) -> dict[str, Any]:
        body = {"type": "text", "text": {"body": words}}
        return {"from_user_id": ident, "id": mid, **body, **more}

    async def chats() -> list[dict[str, Any]]:
        listed = await client.get("/v1/whatsapp/conversations", headers=owner.headers)
        assert listed.status_code == 200, listed.text
        rows: list[dict[str, Any]] = listed.json()
        return rows

    async def write(chat: str, key: str, **data: Any) -> httpx.Response:
        return await client.post(
            f"/v1/whatsapp/conversations/{chat}/messages",
            headers={**owner.headers, "Idempotency-Key": key},
            json=data,
        )

    first, second = "IN.13491208655302741918", "IN.ENT.99Ab"
    await hook(contacts=[person(first)], messages=[text_from(first, "u1", "Price?")])
    await hook(contacts=[person(first)], messages=[text_from(first, "u2", "Hello?")])
    (chat,) = await chats()
    assert (chat["name"], chat["phone"], chat["username"]) == ("Pablo", None, "pablo.m")
    assert chat["numberNotShared"] and chat["canAskNumber"] and chat["leadId"]
    assert chat["unreadCount"] == 2

    # Replies, reactions and the "share your number" button go to the id, never to a number.
    assert (await write(chat["id"], "k1", kind="text", body="Rs 500")).status_code == 202
    asked = await write(chat["id"], "k2", kind="contact_request", body="Your number?")
    assert asked.status_code == 202, asked.text
    while await send_once(worker):
        pass
    assert [(m["recipient"], m["type"]) for m in sent] == [
        (first, "text"),
        (first, "interactive"),
    ]
    assert all("to" not in m for m in sent)
    assert sent[1]["interactive"] == {
        "type": "request_contact_info",
        "body": {"text": "Your number?"},
        "action": {"name": "request_contact_info"},
    }
    update = {"id": "wamid.out1", "status": "delivered", "recipient_user_id": first}
    await hook(contacts=[person(first)], statuses=[update])
    rows = (
        await client.get(f"/v1/whatsapp/conversations/{chat['id']}/messages", headers=owner.headers)
    ).json()
    assert next(r for r in rows if r["body"] == "Rs 500")["status"] == "delivered"

    # Someone else's card is not their number; the answer to the button is.
    def card(mid: str, origin: str, phone: str) -> dict[str, Any]:
        phones = [{"phone": f"+{phone}", "wa_id": phone, "type": "CELL"}]
        people = [{"origin": origin, "phones": phones}]
        return {"from_user_id": first, "id": mid, "type": "contacts", "contacts": people}

    await hook(contacts=[person(first)], messages=[card("u3", "other", "919833300077")])
    assert (await chats())[0]["phone"] is None
    await hook(contacts=[person(first)], messages=[card("u4", "contact_request", "919833300088")])
    (chat,) = await chats()
    assert chat["phone"] == "+919833300088" and not chat["canAskNumber"]
    assert (await write(chat["id"], "k3", kind="contact_request", body="?")).status_code == 409

    # Typed on the phone to the same person: in the same chat.
    echo = {"from": "919876544444", "to_user_id": first, "id": "e1", "type": "text"}
    await hook("smb_message_echoes", message_echoes=[{**echo, "text": {"body": "Hi"}}])

    # A new phone number means a new id; the customer stays one.
    moved = {
        "type": "user_changed_user_id",
        "body": "User changed",
        "previous_user_id": first,
        "user_id": second,
    }
    await hook(messages=[{"id": "s1", "type": "system", "system": moved}])
    await hook(contacts=[person(second)], messages=[text_from(second, "u5", "New phone")])
    shown = {"previous_user_id": second, "user_id": first, "wa_id": "919833300099"}
    (chat,) = await chats()
    assert chat["phone"] == "+919833300088" and chat["lastMessageBody"] == "New phone"
    await hook(
        messages=[
            {"id": "s2", "type": "system", "system": {"type": "user_changed_number", **shown}}
        ]
    )
    (chat,) = await chats()
    assert chat["phone"] == "+919833300099"

    # With the number shown, replies use it; a customer first met by number is known without it.
    await hook(
        contacts=[person(first, wa_id="919833300099")],
        messages=[text_from(first, "u6", "Here", **{"from": "919833300099"})],
    )
    assert (await write(chat["id"], "k4", kind="text", body="OK")).status_code == 202
    while await send_once(worker):
        pass
    assert sent[-1]["to"] == "919833300099" and "recipient" not in sent[-1]
    async with admin_engine.connect() as db:
        assert await db.scalar(text("SELECT count(*) FROM contacts")) == 1
        assert await db.scalar(text("SELECT count(*) FROM leads")) == 1
        failed = "SELECT count(*) FROM raw_events WHERE status = 'failed'"
        assert await db.scalar(text(failed)) == 0


async def test_two_chats_of_one_whatsapp_customer_merge_into_one(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    meta_app: None,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    """Known by number, then writing without it: two customers until the number arrives. Janus
    asks a person to merge them, and the merge leaves one chat with every message."""
    from janus_api.whatsapp import meta

    async def fake(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        return {"display_phone_number": "+91 98765 44444"}

    async def exchange(app_id: str, secret: str, code: str) -> str:
        return "business-token"

    monkeypatch.setattr(meta, "request", fake)
    monkeypatch.setattr(meta, "exchange_code", exchange)
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/whatsapp/embedded-signup",
        headers=owner.headers,
        json={"code": "one-time-code-xyz", "wabaId": "105554400", "phoneNumberId": "104440002"},
    )
    assert made.status_code == 201, made.text
    ident, number = "IN.777", "919833300011"

    async def say(mid: str, words: str, ago: int, **who: str) -> None:
        item = {"id": mid, "type": "text", "text": {"body": words}, **who}
        item["timestamp"] = str(int(time.time()) - ago)
        value = {"metadata": {"phone_number_id": "104440002"}, "messages": [item]}
        entry = {"id": "105554400", "changes": [{"field": "messages", "value": value}]}
        body = {"object": "whatsapp_business_account", "entry": [entry]}
        assert (await deliver(client, body)).status_code == 200
        await drain(worker)

    await say("m1", "stop", 90, **{"from": number})
    await say("m2", "Without my number", 60, from_user_id=ident)
    async with admin_engine.connect() as db:
        assert await db.scalar(text("SELECT count(*) FROM crm_duplicate_groups")) == 0
    await say("m3", "With it again", 30, **{"from": number, "from_user_id": ident})
    listed = (await client.get("/v1/whatsapp/conversations", headers=owner.headers)).json()
    assert {c["lastMessageBody"] for c in listed} == {"stop", "With it again"}
    async with admin_engine.connect() as db:
        group = (await db.execute(text("SELECT * FROM crm_duplicate_groups"))).one()
        keep = await db.scalar(text("SELECT id FROM contacts WHERE phone_e164 IS NOT NULL"))
    assert group.match_field == "whatsapp_account" and group.status == "pending"
    from janus_api.crm import duplicates

    async with async_sessionmaker(admin_engine)() as db, db.begin():
        await duplicates.scan(db, group.tenant_id)  # The regular check does not drop it.
    async with async_sessionmaker(admin_engine)() as db, db.begin():
        await duplicates.merge_contacts(db, group.tenant_id, 1, group.id, int(keep or 0))
    (chat,) = (await client.get("/v1/whatsapp/conversations", headers=owner.headers)).json()
    assert chat["phone"] == f"+{number}" and chat["lastMessageBody"] == "With it again"
    assert chat["optedOut"]  # STOP on either chat stands.
    rows = (
        await client.get(f"/v1/whatsapp/conversations/{chat['id']}/messages", headers=owner.headers)
    ).json()
    said = [r["body"] for r in rows if r["direction"] == "inbound"]
    assert sorted(said) == ["With it again", "Without my number", "stop"]
    await say("m4", "Still me", 5, from_user_id=ident)
    async with admin_engine.connect() as db:
        live = "SELECT count(*) FROM contacts WHERE archived_at IS NULL"
        assert await db.scalar(text(live)) == 1
