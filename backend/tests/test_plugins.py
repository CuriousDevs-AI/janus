"""Plugins (connect once for the company) and their routes (switch on per CRM)."""

import importlib.util
import json
import os
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.core.config import get_settings
from janus_api.core.security import cipher, now
from janus_api.worker.service import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def drain(worker: async_sessionmaker[AsyncSession]) -> None:
    while await run_once(worker):
        pass


async def crms(client: httpx.AsyncClient, owner: Account) -> tuple[str, str]:
    """The default CRM and a second one, "Exports"."""
    listed = (await client.get("/v1/crm-workspaces", headers=owner.headers)).json()
    default = next(c["id"] for c in listed if c["isDefault"])
    made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    assert made.status_code == 201, made.text
    return default, made.json()["id"]


async def connect(
    client: httpx.AsyncClient, owner: Account, plugin: str, **extra: Any
) -> dict[str, Any]:
    made = await client.post(
        "/v1/plugins/connections",
        headers=owner.headers,
        json={"plugin": plugin, "label": f"{plugin} test", **extra},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def send(
    client: httpx.AsyncClient, connection: dict[str, Any], payload: dict[str, Any]
) -> httpx.Response:
    """A Zapier/Make-style delivery: JSON with the token in the X-Janus-Token header."""
    return await client.post(
        httpx.URL(connection["callbackUrl"]).path,
        content=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Janus-Token": connection["secret"]},
    )


async def leads(client: httpx.AsyncClient, owner: Account) -> list[dict[str, Any]]:
    response = await client.get("/v1/leads", headers=owner.headers)
    assert response.status_code == 200, response.text
    return list(response.json())


async def route_of(client: httpx.AsyncClient, owner: Account, connection_id: str) -> dict[str, Any]:
    rows = (await client.get("/v1/plugins/routes", headers=owner.headers)).json()
    return next(r for r in rows if r["connectionId"] == connection_id)


async def test_catalogue_is_complete_and_honest(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    settings = get_settings()
    for key in ("meta_app_id", "meta_es_config_id"):
        monkeypatch.setattr(settings, key, "")
    monkeypatch.setattr(settings, "meta_app_secret", SecretStr(""))
    response = await client.get("/v1/plugins/catalog", headers=owner.headers)
    assert response.status_code == 200, response.text
    by_key = {p["key"]: p for c in response.json() for p in c["plugins"]}
    categories = [c["name"] for c in response.json()]
    assert categories[:8] == [
        "Marketplaces",
        "Ads",
        "Messaging",
        "Email",
        "Forms & sheets",
        "Telephony",
        "Automation tools",
        "Bring your data",
    ]
    # Every lead plugin family is built now: marketplaces (tests/test_marketplaces.py), forms
    # (tests/test_forms_family.py) and Meta (tests/test_meta_plugins.py); none is "coming next".
    for key in ("indiamart", "justdial", "tradeindia", "google_sheets", "meta_lead_ads"):
        assert by_key[key]["availability"] != "coming_next", key
    # Built, but this server has no Meta app yet: it says so (tests/test_meta_plugins.py).
    assert by_key["meta_lead_ads"]["availability"] == "needs_approval"
    assert by_key["razorpay"]["availability"] == "later"
    assert by_key["indiamart"]["india"] and by_key["indiamart"]["repeatDefault"] == "open_lead"
    for key in (
        "webhook",
        "website_form",
        "rest_api",
        "csv_import",
        "exotel",
        "knowlarity",
        "myoperator",
        "tata_tele",
        "google_ads",
        "zapier",
        "make",
        "whatsapp",
        "email_inbox",
    ):
        assert by_key[key]["availability"] == "available", key
    # Without Meta's app credentials on this server, the Meta sign-in says so instead of pretending.
    methods = {m["method"]: m for m in by_key["whatsapp"]["methods"]}
    assert not methods["oauth"]["available"]
    assert "approved by Meta" in methods["oauth"]["reason"]
    assert methods["number"]["available"]
    for key, value in {
        "meta_app_id": "1",
        "meta_app_secret": SecretStr("s"),
        "meta_es_config_id": "c",
        "meta_graph_version": "v27.0",
    }.items():
        monkeypatch.setattr(settings, key, value)
    again = (await client.get("/v1/plugins/catalog", headers=owner.headers)).json()
    wa = next(p for c in again for p in c["plugins"] if p["key"] == "whatsapp")
    assert all(m["available"] for m in wa["methods"])
    # A plugin that is not built cannot be connected, whatever the client sends.
    refused = await client.post(
        "/v1/plugins/connections",
        headers=owner.headers,
        json={"plugin": "meta_lead_ads", "label": "Delhi"},
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "plugin_unavailable"


@pytest.mark.parametrize("role", ["manager", "agent"])
async def test_only_owners_and_admins_manage_plugins_and_routes(
    client: httpx.AsyncClient, mailbox: Mailbox, role: str
) -> None:
    owner = await signup(client, mailbox)
    connection = await connect(client, owner, "zapier")
    route = await route_of(client, owner, connection["id"])
    member = await accept_new(client, await invite(client, mailbox, owner, "m@example.com", role))
    assert (await client.get("/v1/plugins/catalog", headers=member)).status_code == 200
    for method, path, body in [
        ("GET", "/v1/plugins/connections", None),
        ("POST", "/v1/plugins/connections", {"plugin": "make", "label": "Mine"}),
        ("PATCH", f"/v1/plugins/connections/{connection['id']}", {"label": "Renamed"}),
        ("POST", f"/v1/plugins/connections/{connection['id']}/disconnect", None),
        ("POST", f"/v1/plugins/connections/{connection['id']}/test", {}),
        ("GET", f"/v1/plugins/connections/{connection['id']}/events", None),
        ("GET", "/v1/plugins/routes", None),
        ("PATCH", f"/v1/plugins/routes/{route['id']}", {"enabled": False}),
        ("DELETE", f"/v1/plugins/routes/{route['id']}", None),
    ]:
        response = await client.request(method, path, headers=member, json=body)
        assert response.status_code == 403, (method, path, response.text)
    # The owner may do all of it.
    assert (
        await client.patch(
            f"/v1/plugins/routes/{route['id']}", headers=owner.headers, json={"enabled": False}
        )
    ).status_code == 200
    # An unverified owner may not (as with lead sources).
    other = await signup(client, mailbox, "unverified@example.com", verify=False)
    assert (await client.get("/v1/plugins/connections", headers=other.headers)).status_code == 403


async def test_route_is_taken_when_the_event_arrives(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    connection = await connect(client, owner, "zapier", crmId=int(sales))
    route = await route_of(client, owner, connection["id"])
    assert route["crmId"] == sales and route["connectionHealth"] == "connected"
    received = await send(client, connection, {"event_id": "e1", "phone": "9876543210"})
    assert received.status_code == 200, received.text
    # Someone moves the source to Exports before the worker gets to the event.
    moved = await client.patch(
        f"/v1/plugins/routes/{route['id']}", headers=owner.headers, json={"crmId": int(exports)}
    )
    assert moved.status_code == 200 and moved.json()["crmId"] == exports
    await drain(worker)
    (first,) = await leads(client, owner)
    assert first["crmId"] == sales  # where it was going when it arrived
    await send(client, connection, {"event_id": "e2", "phone": "9876500000"})
    await drain(worker)
    second = next(lead for lead in await leads(client, owner) if lead["id"] != first["id"])
    assert second["crmId"] == exports


async def test_one_connection_feeds_two_crms_with_filters(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    connection = await connect(client, owner, "make", crmId=int(sales))
    made = await client.post(
        "/v1/plugins/routes",
        headers=owner.headers,
        json={
            "connectionId": int(connection["id"]),
            "crmId": int(exports),
            "stage": "contacted",
            "sourceLabel": "Make – exports",
        },
    )
    assert made.status_code == 201, made.text
    again = await client.post(
        "/v1/plugins/routes",
        headers=owner.headers,
        json={"connectionId": int(connection["id"]), "crmId": int(exports)},
    )
    assert again.status_code == 409
    await send(client, connection, {"event_id": "both", "phone": "9876543210"})
    await drain(worker)
    found = await leads(client, owner)
    assert sorted(lead["crmId"] for lead in found) == sorted([sales, exports])
    exported = next(lead for lead in found if lead["crmId"] == exports)
    assert exported["stage"] == "contacted" and exported["sourceLabel"] == "Make – exports"
    # A filter: Exports takes only the "export" campaign from now on.
    await client.patch(
        f"/v1/plugins/routes/{made.json()['id']}",
        headers=owner.headers,
        json={"filter": [{"field": "campaign", "values": ["Export"]}]},
    )
    await send(
        client, connection, {"event_id": "local", "phone": "9876500001", "campaign": "Local"}
    )
    await send(
        client, connection, {"event_id": "abroad", "phone": "9876500002", "campaign": "export"}
    )
    await drain(worker)
    found = await leads(client, owner)
    by_phone: dict[str, list[str]] = {}
    for lead in found:
        by_phone.setdefault(lead["phone"], []).append(lead["crmId"])
    assert by_phone["+919876500001"] == [sales]
    assert sorted(by_phone["+919876500002"]) == sorted([sales, exports])
    log = (
        await client.get(
            f"/v1/plugins/connections/{connection['id']}/events", headers=owner.headers
        )
    ).json()
    assert len(log) == 5 and {e["crmName"] for e in log} == {"Sales", "Exports"}
    # Switched off everywhere: what arrives is kept, said plainly, and can be retried later.
    for row in (await client.get("/v1/plugins/routes", headers=owner.headers)).json():
        await client.patch(
            f"/v1/plugins/routes/{row['id']}", headers=owner.headers, json={"enabled": False}
        )
    await send(client, connection, {"event_id": "nowhere", "phone": "9876500003"})
    await drain(worker)
    latest = (
        await client.get(
            f"/v1/plugins/connections/{connection['id']}/events", headers=owner.headers
        )
    ).json()[0]
    assert latest["result"] == "not_routed" and latest["retryable"]
    assert latest["summary"] == "Not switched on in any CRM when it arrived"
    health = (
        await client.get(f"/v1/plugins/connections/{connection['id']}", headers=owner.headers)
    ).json()
    assert health["health"] == "needs_attention" and "Not switched on" in health["healthReason"]
    retry = f"/v1/plugins/connections/{connection['id']}/events/{latest['id']}/retry"
    assert (await client.post(retry, headers=owner.headers)).status_code == 409
    await client.patch(
        f"/v1/plugins/routes/{made.json()['id']}",
        headers=owner.headers,
        json={"enabled": True, "filter": []},
    )
    retried = await client.post(retry, headers=owner.headers)
    assert retried.status_code == 200, retried.text
    await drain(worker)
    assert any(
        lead["phone"] == "+919876500003" and lead["crmId"] == exports
        for lead in await leads(client, owner)
    )


async def test_repeat_enquiry_joins_the_open_lead_or_makes_a_new_one(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    connection = await connect(client, owner, "google_ads")
    route = await route_of(client, owner, connection["id"])
    assert route["repeatMode"] == "open_lead"  # an ads plugin's default
    zap = await connect(client, owner, "zapier")
    assert (await route_of(client, owner, zap["id"]))["repeatMode"] == "new_lead"

    def form(lead_id: str, need: str) -> dict[str, Any]:
        return {
            "lead_id": lead_id,
            "google_key": connection["secret"],
            "user_column_data": [
                {"column_id": "FULL_NAME", "string_value": "Asha"},
                {"column_id": "PHONE_NUMBER", "string_value": "+919876543210"},
            ],
            "campaign_id": need,
        }

    path = httpx.URL(connection["callbackUrl"]).path
    assert (await client.post(path, json=form("g1", "111"))).status_code == 200
    await drain(worker)
    assert (await client.post(path, json=form("g2", "222"))).status_code == 200
    await drain(worker)
    (lead,) = await leads(client, owner)
    log = (
        await client.get(
            f"/v1/plugins/connections/{connection['id']}/events", headers=owner.headers
        )
    ).json()
    assert [e["result"] for e in log] == ["added_to_lead", "new_profile"]
    assert log[0]["leadId"] == lead["id"]
    notes = (await client.get(f"/v1/leads/{lead['id']}/notes", headers=owner.headers)).json()
    assert any("Repeat enquiry" in n["body"] and "222" in n["body"] for n in notes)
    # Switched to "always a new lead", the next enquiry is a lead of its own.
    await client.patch(
        f"/v1/plugins/routes/{route['id']}", headers=owner.headers, json={"repeatMode": "new_lead"}
    )
    await client.post(path, json=form("g3", "333"))
    await drain(worker)
    assert len(await leads(client, owner)) == 2


async def test_owner_rules_fixed_round_robin_and_by_field(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    ids = []
    for name in ("asha", "ravi"):
        headers = await accept_new(client, await invite(client, mailbox, owner, f"{name}@x.in"))
        ids.append(int((await client.get("/v1/me", headers=headers)).json()["user"]["id"]))
    connection = await connect(client, owner, "zapier")
    route = await route_of(client, owner, connection["id"])
    patch = f"/v1/plugins/routes/{route['id']}"
    bad = await client.patch(
        patch, headers=owner.headers, json={"ownerRule": "fixed", "ownerRules": {}}
    )
    assert bad.status_code == 422
    stranger = await client.patch(
        patch,
        headers=owner.headers,
        json={"ownerRule": "fixed", "ownerRules": {"userId": 999999}},
    )
    assert stranger.status_code == 422
    await client.patch(
        patch,
        headers=owner.headers,
        json={"ownerRule": "round_robin", "ownerRules": {"members": ids}},
    )
    for n in range(4):
        await send(client, connection, {"event_id": f"rr{n}", "phone": f"98765000{n:02d}"})
    await drain(worker)
    owners = [
        int(lead["ownerId"])
        for lead in sorted(await leads(client, owner), key=lambda x: int(x["id"]))
    ]
    assert owners == [ids[0], ids[1], ids[0], ids[1]]
    await client.patch(
        patch,
        headers=owner.headers,
        json={
            "ownerRule": "by_field",
            "ownerRules": {
                "userId": ids[0],
                "field": "city",
                "rules": [{"value": "Pune", "userId": ids[1]}],
            },
        },
    )
    await send(client, connection, {"event_id": "pune", "phone": "9876511111", "city": "pune"})
    await send(client, connection, {"event_id": "goa", "phone": "9876522222", "city": "Goa"})
    await drain(worker)
    by_phone = {lead["phone"]: int(lead["ownerId"]) for lead in await leads(client, owner)}
    assert by_phone["+919876511111"] == ids[1] and by_phone["+919876522222"] == ids[0]
    await client.patch(
        patch, headers=owner.headers, json={"ownerRule": "fixed", "ownerRules": {"userId": ids[1]}}
    )
    await send(client, connection, {"event_id": "fixed", "phone": "9876533333"})
    await drain(worker)
    by_phone = {lead["phone"]: int(lead["ownerId"]) for lead in await leads(client, owner)}
    assert by_phone["+919876533333"] == ids[1]


async def test_anyone_in_sales_sees_what_is_on_without_settings(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent_headers = await accept_new(client, await invite(client, mailbox, owner, "asha@x.in"))
    asha = int((await client.get("/v1/me", headers=agent_headers)).json()["user"]["id"])
    on = await connect(client, owner, "zapier")
    off = await connect(client, owner, "make")
    on_route = await route_of(client, owner, on["id"])
    off_route = await route_of(client, owner, off["id"])
    set_owner = await client.patch(
        f"/v1/plugins/routes/{on_route['id']}",
        headers=owner.headers,
        json={"ownerRule": "round_robin", "ownerRules": {"members": [asha]}},
    )
    assert set_owner.status_code == 200, set_owner.text
    await client.patch(
        f"/v1/plugins/routes/{off_route['id']}", headers=owner.headers, json={"enabled": False}
    )
    response = await client.get("/v1/plugins/routes/summary", headers=agent_headers)
    assert response.status_code == 200, response.text
    (row,) = response.json()
    assert row["connectionId"] == on["id"] and row["ownerRule"] == "round_robin"
    assert len(row["ownerNames"]) == 1 and row["ownerNames"][0]  # by name, never an id
    assert "fieldMapping" not in row and "filter" not in row and "endpoint" not in row
    # Another company's routes never show.
    other = await signup(client, mailbox, "other@example.com")
    assert (await client.get("/v1/plugins/routes/summary", headers=other.headers)).json() == []


async def test_webhook_tokens_ride_in_a_header(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    myoperator = await connect(client, owner, "myoperator")
    assert "token=" not in myoperator["callbackUrl"]
    assert myoperator["endpoint"]["auth"] == "header"
    assert myoperator["secretKind"] == "token"
    call = {
        "event_id": "c1",
        "channel": "call",
        "event_type": "call.end",
        "direction": "incoming",
        "customer_identifier": "+919876543210",
    }
    path = httpx.URL(myoperator["callbackUrl"]).path
    in_query = await client.post(path, params={"token": myoperator["secret"]}, json=call)
    assert in_query.status_code == 401
    assert (
        await client.post(path, json=call, headers={"X-Janus-Token": myoperator["secret"]})
    ).status_code == 200
    # A URL handed out with ?token= before headers were required keeps working.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE plugin_connections SET config = '{\"query_token\": true}' WHERE id = :id"),
            {"id": int(myoperator["id"])},
        )
    call["event_id"] = "c2"
    assert (
        await client.post(path, params={"token": myoperator["secret"]}, json=call)
    ).status_code == 200
    # Exotel cannot send headers: its URL carries the token.
    exotel = await connect(client, owner, "exotel")
    assert exotel["callbackUrl"].endswith(f"?token={exotel['secret']}")
    # A new token goes back to the header, even for the old URL.
    rotated = await client.post(
        f"/v1/plugins/connections/{myoperator['id']}/rotate-secret", headers=owner.headers
    )
    call["event_id"] = "c3"
    assert (
        await client.post(path, params={"token": rotated.json()["secret"]}, json=call)
    ).status_code == 401
    from janus_api.core.redact import redact

    assert redact(f"POST {path}?token=abc&x=1") == f"POST {path}?token=[redacted]&x=1"


async def test_send_a_test_lead_rename_disconnect_and_reconnect(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    connection = await connect(client, owner, "webhook")
    base = f"/v1/plugins/connections/{connection['id']}"
    tested = await client.post(f"{base}/test", headers=owner.headers, json={"sendTestLead": True})
    assert tested.status_code == 200, tested.text
    assert tested.json()["ok"] and tested.json()["testEventId"]
    await drain(worker)
    (lead,) = await leads(client, owner)
    assert lead["contactName"] == "Test lead from Janus"
    renamed = await client.patch(base, headers=owner.headers, json={"label": "Booking system"})
    assert renamed.json()["label"] == "Booking system"
    assert (await client.post(f"{base}/disconnect", headers=owner.headers)).status_code == 204
    out = (await client.get(base, headers=owner.headers)).json()
    assert out["health"] == "disconnected"
    route = await route_of(client, owner, connection["id"])
    refused = await client.patch(
        f"/v1/plugins/routes/{route['id']}", headers=owner.headers, json={"enabled": True}
    )
    assert (
        refused.status_code == 409 and "Business Management" in refused.json()["error"]["message"]
    )
    assert (await client.post(f"{base}/reconnect", headers=owner.headers)).json()["status"] == (
        "connected"
    )


async def test_web_form_goes_through_the_pipeline(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    member = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    rep_id = (await client.get("/v1/me", headers=member)).json()["user"]["id"]
    form = await client.post(
        f"/v1/web-forms?crm_id={exports}",
        headers=owner.headers,
        json={
            "name": "Contact us",
            "slug": "contact-us-pipeline",
            "fieldsConfig": [
                {"name": "name", "label": "Name"},
                {"name": "mobile", "label": "Mobile", "mapTo": "phone"},
                {"name": "message", "label": "Message"},
            ],
        },
    )
    assert form.status_code == 201, form.text
    connections = (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    web = next(c for c in connections if c["plugin"] == "website_form")
    route = await route_of(client, owner, web["id"])
    assert route["crmId"] == exports
    await client.patch(
        f"/v1/plugins/routes/{route['id']}",
        headers=owner.headers,
        json={"ownerRule": "fixed", "ownerRules": {"userId": int(rep_id)}},
    )
    answers = {"data": {"name": "Asha", "mobile": "9876543210", "message": "Need 40 chairs"}}
    sent = await client.post("/v1/web-forms/contact-us-pipeline/submit", json=answers)
    assert sent.status_code == 201, sent.text
    assert sent.json()["receiptId"] and not sent.json()["duplicate"]
    # A double click is one submission.
    twice = await client.post("/v1/web-forms/contact-us-pipeline/submit", json=answers)
    assert twice.json() == {**sent.json(), "duplicate": True}
    empty = await client.post("/v1/web-forms/contact-us-pipeline/submit", json={"data": {}})
    assert empty.status_code == 422
    assert await leads(client, owner) == []  # made by the worker, with retries
    await drain(worker)
    (lead,) = await leads(client, owner)
    assert lead["crmId"] == exports and lead["ownerId"] == rep_id and lead["source"] == "website"
    assert lead["requirement"] == "Need 40 chairs"
    log = await client.get(f"/v1/plugins/connections/{web['id']}/events", headers=owner.headers)
    assert log.json()[0]["result"] == "new_profile"


async def test_backfill_keeps_existing_sources_and_numbers_working(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    """Rows made before plugins existed (no account, CRM on the source and the number) are
    adopted by the migration's backfill and keep receiving into the same CRM."""
    from tests.test_ingestion import deliver, events, source

    owner = await signup(client, mailbox)
    _, exports = await crms(client, owner)
    webhook = await source(client, owner, crmId=int(exports))
    paused = await source(client, owner, name="Old form")
    await client.put(
        f"/v1/sources/{paused['id']}",
        headers=owner.headers,
        json={"name": "Old", "status": "available"},
    )
    async with admin_engine.begin() as db:
        # As the rows were before 0152: no account, no route.
        await db.execute(text("UPDATE source_connections SET plugin_connection_id = NULL"))
        await db.execute(text("DELETE FROM plugin_routes"))
        await db.execute(text("DELETE FROM plugin_connections"))
        tenant = owner.tenant_id
        source_id = await db.scalar(
            text(
                "INSERT INTO source_connections (tenant_id, name, kind, preset, field_mapping,"
                " public_key, status, allowed_origins, description)"
                " VALUES (:t, 'WhatsApp Business', 'oauth', 'custom', '[]', :k, 'connected',"
                " '{}', '') RETURNING id"
            ),
            {"t": tenant, "k": "k" * 43},
        )
        await db.execute(
            text(
                "INSERT INTO whatsapp_connections (tenant_id, connection_id, waba_id,"
                " phone_number_id, display_phone, verified_name, access_token_encrypted,"
                " app_secret_encrypted, verify_token_hash, crm_id, label, provider, channel)"
                " VALUES (:t, :s, 'w1', 'p1', '+91 98765 11111', 'Shop', 'x', 'x', 'h', :crm,"
                " 'Front desk', 'meta', 'whatsapp')"
            ),
            {"t": tenant, "s": source_id, "crm": int(exports)},
        )
    path = Path(__file__).parents[1] / "migrations" / "versions" / "0152_plugins.py"
    spec = importlib.util.spec_from_file_location("migration_0152", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    async with admin_engine.begin() as db:
        await db.run_sync(migration._backfill_sources)
    connections = {
        c["label"]: c
        for c in (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    }
    assert connections["Front desk"]["plugin"] == "whatsapp"
    assert connections["Front desk"]["routes"][0]["crmId"] == exports
    assert connections["Sales enquiries"]["routes"][0]["crmId"] == exports
    assert connections["Old"]["status"] == "disconnected"  # paused stays shut
    # The old WhatsApp row no longer shows "needs setup" on the old list either.
    listed = {s["name"]: s for s in (await client.get("/v1/sources", headers=owner.headers)).json()}
    assert listed["WhatsApp Business"]["healthStatus"] != "needs_setup"
    assert (await deliver(client, webhook, {"phone": "9876543210"})).status_code == 202
    await drain(worker)
    event = (await events(client, owner, webhook))[0]
    lead = (await client.get(f"/v1/leads/{event['leadId']}", headers=owner.headers)).json()
    assert lead["crmId"] == exports


async def _connect_number(
    client: httpx.AsyncClient, owner: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    from janus_api.whatsapp import meta

    async def phones(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "data": [{"id": "555555555", "display_phone_number": "+91 1", "verified_name": "Shop"}]
        }

    monkeypatch.setattr(meta, "request", phones)
    number = await client.put(
        "/v1/whatsapp/connection",
        headers=owner.headers,
        json={
            "wabaId": "987654321",
            "phoneNumberId": "555555555",
            "accessToken": "real-number-token-from-meta",
            "appSecret": "real-app-secret-of-meta",
            "label": "Main",
        },
    )
    assert number.status_code == 200, number.text


async def test_template_submission_uses_the_real_number(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    from janus_api.channels import registry as channel_registry
    from janus_api.channels.provider import SubmitResult

    owner = await signup(client, mailbox)
    await _connect_number(client, owner, monkeypatch)
    seen: dict[str, Any] = {}

    async def submit(**kwargs: Any) -> SubmitResult:
        seen.update(kwargs)
        return SubmitResult(provider_template_id="tpl-1", status="PENDING")

    monkeypatch.setattr(channel_registry.PROVIDERS["meta_cloud"], "submit_template", submit)
    template = await client.post(
        "/v1/templates",
        headers=owner.headers,
        json={
            "name": "order_ready",
            "channel": "whatsapp",
            "category": "utility",
            "components": {"body": "Your order is ready."},
        },
    )
    assert template.status_code == 201, template.text
    submitted = await client.post(
        f"/v1/channels/templates/{template.json()['id']}/submit", headers=owner.headers
    )
    assert submitted.status_code == 200, submitted.text
    assert (
        seen["waba_id"] == "987654321" and seen["connection_token"] == "real-number-token-from-meta"
    )
    # The number shows in Plugins as a WhatsApp account.
    connections = (await client.get("/v1/plugins/connections", headers=owner.headers)).json()
    assert [c["plugin"] for c in connections] == ["whatsapp"]
    assert connections[0]["singleRoute"]


async def _edited_on_meta(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Account, int]:
    """An owner's approved WhatsApp template, edited once on Meta (mocked) and approved again."""
    from janus_api.channels import registry as channel_registry
    from janus_api.channels.provider import SubmitResult

    owner = await signup(client, mailbox)
    await _connect_number(client, owner, monkeypatch)

    async def answer(**kwargs: Any) -> SubmitResult:
        return SubmitResult(provider_template_id="tpl-1", status="PENDING")

    provider = channel_registry.PROVIDERS["meta_cloud"]
    monkeypatch.setattr(provider, "submit_template", answer)
    monkeypatch.setattr(provider, "edit_template", answer)
    made = await client.post(
        "/v1/templates",
        headers=owner.headers,
        json={
            "name": "order_ready",
            "channel": "whatsapp",
            "category": "utility",
            "components": {"body": "Ready."},
        },
    )
    assert made.status_code == 201, made.text
    tid = int(made.json()["id"])
    on_meta = f"/v1/channels/templates/{tid}"
    assert (await client.post(f"{on_meta}/submit", headers=owner.headers)).status_code == 200
    # Meta approves it, before and after the edit (its webhook sets the status).
    await _approve(admin_engine, tid)
    edited = await client.post(f"{on_meta}/edit-on-provider", headers=owner.headers)
    assert edited.status_code == 200, edited.text
    await _approve(admin_engine, tid)
    return owner, tid


async def _approve(admin_engine: AsyncEngine, tid: int) -> None:
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE message_templates SET status = 'approved' WHERE id = :id"), {"id": tid}
        )


async def _parts(admin_engine: AsyncEngine, tid: int) -> dict[str, Any]:
    async with admin_engine.connect() as db:
        parts: dict[str, Any] = await db.scalar(
            text("SELECT components FROM message_templates WHERE id = :id"), {"id": tid}
        )
    return parts


async def test_saving_a_template_keeps_the_count_of_its_edits_on_meta(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Meta allows one edit of an approved template a day: the edit times Janus keeps with the
    template's parts are never handed to the editor, and outlive a save of what it loaded."""
    owner, tid = await _edited_on_meta(client, mailbox, admin_engine, monkeypatch)
    listed = (await client.get("/v1/templates?channel=whatsapp", headers=owner.headers)).json()
    loaded = next(t for t in listed if int(t["id"]) == tid)["components"]
    assert sorted(loaded) == ["body", "buttons", "footer", "header"]

    # The editor sends back the parts as it loaded them, with the body changed.
    form = loaded | {"body": "Ready for pickup."}
    saved = await client.patch(
        f"/v1/templates/{tid}", headers=owner.headers, json={"components": form}
    )
    assert saved.status_code == 200, saved.text
    assert "_edit_times" not in saved.json()["components"]
    parts = await _parts(admin_engine, tid)
    assert parts["body"] == "Ready for pickup."
    assert len(parts["_edit_times"]) == 1
    again = await client.post(
        f"/v1/channels/templates/{tid}/edit-on-provider", headers=owner.headers
    )
    assert again.status_code == 429, again.text
    assert again.json()["error"]["code"] == "edit_limit_daily"
    # A copy is a new draft: it has not been edited on Meta.
    copy = await client.post(f"/v1/templates/{tid}/duplicate", headers=owner.headers)
    assert copy.status_code == 200, copy.text
    assert "_edit_times" not in await _parts(admin_engine, int(copy.json()["id"]))


async def test_meta_edit_limits_are_rolling_windows(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One edit in any 24 hours and ten in any 30 days, as Meta counts them: not a lock for good."""
    owner, tid = await _edited_on_meta(client, mailbox, admin_engine, monkeypatch)
    on_meta = f"/v1/channels/templates/{tid}/edit-on-provider"

    async def edited_days_ago(*days: float) -> None:
        times = [(now() - timedelta(days=d)).isoformat() for d in days]
        async with admin_engine.begin() as db:
            await db.execute(
                text(
                    "UPDATE message_templates SET status = 'approved', components = components"
                    " - '{_edits_today,_edits_month,_last_edit_at}'::text[]"
                    " || jsonb_build_object('_edit_times', CAST(:times AS jsonb)) WHERE id = :id"
                ),
                {"times": json.dumps(times), "id": tid},
            )

    # Two days after the last edit, it may be edited again; then not again that day.
    await edited_days_ago(2)
    assert (await client.post(on_meta, headers=owner.headers)).status_code == 200
    assert len((await _parts(admin_engine, tid))["_edit_times"]) == 2
    await _approve(admin_engine, tid)
    second = await client.post(on_meta, headers=owner.headers)
    assert second.status_code == 429 and second.json()["error"]["code"] == "edit_limit_daily"

    # Ten edits in the last 30 days: refused until the oldest is 30 days old.
    await edited_days_ago(*[29 - 3 * i for i in range(10)])
    month = await client.post(on_meta, headers=owner.headers)
    assert month.status_code == 429 and month.json()["error"]["code"] == "edit_limit_monthly"
    await edited_days_ago(*[31 - 3 * i for i in range(10)])
    assert (await client.post(on_meta, headers=owner.headers)).status_code == 200
    # Edits older than 30 days are no longer kept.
    assert len((await _parts(admin_engine, tid))["_edit_times"]) == 10

    # A template last edited before Janus kept the times (old counts): read by its last edit.
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "UPDATE message_templates SET status = 'approved', components = components"
                " - '_edit_times' || jsonb_build_object('_edits_today', 1, '_edits_month', 1,"
                " '_last_edit_at', CAST(:at AS text)) WHERE id = :id"
            ),
            {"at": (now() - timedelta(days=2)).isoformat(), "id": tid},
        )
    assert (await client.post(on_meta, headers=owner.headers)).status_code == 200
    parts = await _parts(admin_engine, tid)
    assert len(parts["_edit_times"]) == 2 and "_edits_today" not in parts


def test_multifernet_reads_old_secrets_after_a_key_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    old_key = settings.encryption_key.get_secret_value()
    old = Fernet(old_key.encode()).encrypt(b"stored before rotation").decode()
    new_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "encryption_keys", SecretStr(f"{new_key},{old_key}"))
    assert cipher().decrypt(old.encode()) == b"stored before rotation"
    fresh = cipher().encrypt(b"after").decode()
    assert Fernet(new_key.encode()).decrypt(fresh.encode()) == b"after"
    rotated = cipher().rotate(old.encode())
    assert Fernet(new_key.encode()).decrypt(rotated) == b"stored before rotation"
    # Only the single key set: works as before.
    monkeypatch.setattr(settings, "encryption_keys", SecretStr(""))
    assert cipher().decrypt(old.encode()) == b"stored before rotation"


async def test_accounts_and_switches_follow_the_crm_workspaces_a_person_may_use(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    """The rule web forms follow: outside its workspace a switch, and an account that feeds only
    such workspaces, is not found; an account several workspaces share is changed only by
    someone who may use all of them."""
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={
            "name": "Lead desk",
            "permissions": ["sources:manage", "leads:read_own", "leads:write"],
        },
    )
    assert role.status_code == 201, role.text
    # Same role; only Rohan is a member of Exports. Sales has no members: open to both.
    rohan = await accept_new(
        client, await invite(client, mailbox, owner, "rohan@example.com", "Lead desk")
    )
    desk = await accept_new(
        client, await invite(client, mailbox, owner, "desk@example.com", "Lead desk")
    )
    rohan_id = (await client.get("/v1/me", headers=rohan)).json()["user"]["id"]
    added = await client.post(
        f"/v1/crm-workspaces/{exports}/members", headers=owner.headers, json={"userId": rohan_id}
    )
    assert added.status_code == 201, added.text

    private = await connect(client, owner, "zapier", crmId=int(exports))
    shared = await connect(client, owner, "make", crmId=int(sales))
    second = await client.post(
        "/v1/plugins/routes",
        headers=owner.headers,
        json={"connectionId": int(shared["id"]), "crmId": int(exports)},
    )
    assert second.status_code == 201, second.text
    private_route = (await route_of(client, owner, private["id"]))["id"]
    exports_route = second.json()["id"]
    for n, connection in enumerate((private, shared)):
        sent = await send(client, connection, {"event_id": f"w{n}", "phone": f"987654321{n}"})
        assert sent.status_code == 200, sent.text
    await drain(worker)

    async def call(
        who: dict[str, str], method: str, path: str, body: dict[str, Any] | None = None
    ) -> httpx.Response:
        return await client.request(method, f"/v1/plugins/{path}", headers=who, json=body)

    # The lists show the person's own workspaces only, and so do a shared account's figures.
    routes = (await call(desk, "GET", "routes")).json()
    assert [(r["connectionId"], r["crmId"]) for r in routes] == [(shared["id"], sales)]
    assert (await call(desk, "GET", f"routes?crm_id={exports}")).status_code == 404
    summary = (await call(desk, "GET", "routes/summary")).json()
    assert [(r["connectionId"], r["crmId"]) for r in summary] == [(shared["id"], sales)]
    (seen,) = (await call(desk, "GET", "connections")).json()
    assert seen["id"] == shared["id"] and [r["crmId"] for r in seen["routes"]] == [sales]
    assert (seen["received7d"], seen["leads"]) == (1, 1)
    log = (await call(desk, "GET", f"connections/{shared['id']}/events")).json()
    assert [e["crmId"] for e in log] == [sales]
    checks = (await call(desk, "POST", f"connections/{shared['id']}/test", {})).json()["checks"]
    assert [c["name"] for c in checks if c["name"].startswith("CRM: ")] == ["CRM: Sales"]

    # By id, what is outside their workspaces is not found.
    account = f"connections/{private['id']}"
    event = (await call(owner.headers, "GET", f"{account}/events")).json()[0]["id"]
    for method, path, body in [
        ("GET", account, None),
        ("PATCH", account, {"label": "Renamed"}),
        ("POST", f"{account}/disconnect", None),
        ("POST", f"{account}/reconnect", None),
        ("POST", f"{account}/rotate-secret", None),
        ("POST", f"{account}/test", {}),
        ("GET", f"{account}/events", None),
        ("POST", f"{account}/events/{event}/retry", None),
        ("GET", f"{account}/mail", None),
        ("GET", f"{account}/calls", None),
        ("PATCH", f"{account}/calls", {"leadMode": "all"}),
        ("GET", f"google/{account}", None),
        ("GET", f"typeform/{account}", None),
        ("GET", f"meta/{account}/pages", None),
        ("GET", f"marketplaces/{private['id']}", None),
        ("POST", f"marketplaces/{private['id']}/fetch", {}),
        ("POST", "routes", {"connectionId": int(private["id"]), "crmId": int(sales)}),
        ("PATCH", f"routes/{private_route}", {"enabled": False}),
        ("DELETE", f"routes/{private_route}", None),
        ("PATCH", f"routes/{exports_route}", {"enabled": False}),
        ("DELETE", f"routes/{exports_route}", None),
    ]:
        refused = await call(desk, method, path, body)
        assert refused.status_code == 404, (method, path, refused.text)

    # A shared account: what would change it for Exports too is refused.
    account = f"connections/{shared['id']}"
    for method, path, body in [
        ("PATCH", account, {"label": "Renamed"}),
        ("POST", f"{account}/disconnect", None),
        ("POST", f"{account}/reconnect", None),
        ("POST", f"{account}/rotate-secret", None),
        ("POST", f"{account}/test", {"sendTestLead": True}),
    ]:
        refused = await call(desk, method, path, body)
        assert refused.status_code == 403, (method, path, refused.text)
        assert refused.json()["error"]["code"] == "shared_connection"
    sales_route = f"routes/{routes[0]['id']}"
    switched = await call(desk, "PATCH", sales_route, {"enabled": False})
    assert switched.status_code == 200 and switched.json()["enabled"] is False

    # Nothing new is filed in a workspace they may not use, and no switch moves there.
    made = await call(
        desk, "POST", "connections", {"plugin": "zapier", "label": "Mine", "crmId": int(exports)}
    )
    assert made.status_code == 422 and made.json()["error"]["code"] == "invalid_crm"
    moved = await call(desk, "PATCH", sales_route, {"crmId": int(exports)})
    assert moved.status_code == 422

    # Nothing above changed the Exports side, and it still takes leads.
    kept = {r["id"]: r for r in (await call(owner.headers, "GET", "routes")).json()}
    assert kept[private_route]["enabled"] and kept[exports_route]["enabled"]
    assert kept[private_route]["connectionHealth"] == "connected"

    # Rohan may use every workspace these feed: he manages both.
    assert len((await call(rohan, "GET", "connections")).json()) == 2
    renamed = await call(rohan, "PATCH", account, {"label": "Our scenario"})
    assert renamed.status_code == 200, renamed.text
    off = await call(rohan, "PATCH", f"routes/{private_route}", {"enabled": False})
    assert off.status_code == 200, off.text
    gone = await call(rohan, "POST", f"connections/{private['id']}/disconnect")
    assert gone.status_code == 204, gone.text


async def _desk(
    client: httpx.AsyncClient, mailbox: Mailbox, owner: Account, exports: str
) -> tuple[dict[str, str], dict[str, str]]:
    """Two people with sources:manage: Rohan is in Exports, Desk is not (Sales is open)."""
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Lead desk", "permissions": ["sources:manage", "leads:read_own"]},
    )
    assert role.status_code == 201, role.text
    rohan = await accept_new(
        client, await invite(client, mailbox, owner, "rohan@example.com", "Lead desk")
    )
    desk = await accept_new(
        client, await invite(client, mailbox, owner, "desk@example.com", "Lead desk")
    )
    rohan_id = (await client.get("/v1/me", headers=rohan)).json()["user"]["id"]
    added = await client.post(
        f"/v1/crm-workspaces/{exports}/members", headers=owner.headers, json={"userId": rohan_id}
    )
    assert added.status_code == 201, added.text
    return rohan, desk


async def test_lead_sources_follow_the_crm_workspaces_a_person_may_use(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    """/v1/sources answers as the plugins API: a source outside the person's workspaces is not
    found, one shared with such a workspace is not changed, nothing is filed there, and the
    totals count their workspaces only. Leads keep arriving."""
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    rohan, desk = await _desk(client, mailbox, owner, exports)

    private = await connect(client, owner, "zapier", crmId=int(exports))
    rest = await connect(client, owner, "rest_api", crmId=int(exports))
    shared = await connect(client, owner, "make", crmId=int(sales))
    both = await client.post(
        "/v1/plugins/routes",
        headers=owner.headers,
        json={"connectionId": int(shared["id"]), "crmId": int(exports)},
    )
    assert both.status_code == 201, both.text
    for n, connection in enumerate((private, shared)):
        sent = await send(client, connection, {"event_id": f"s{n}", "phone": f"987650000{n}"})
        assert sent.status_code == 200, sent.text
    await drain(worker)
    source = private["endpoint"]["sourceId"]
    key_source = rest["endpoint"]["sourceId"]
    shared_source = shared["endpoint"]["sourceId"]
    event = (await client.get(f"/v1/sources/{source}/events", headers=owner.headers)).json()
    key = (await client.get(f"/v1/sources/{key_source}/keys", headers=owner.headers)).json()
    assert len(event) == 1 and len(key) == 1

    async def call(
        who: dict[str, str], method: str, path: str, body: dict[str, Any] | None = None
    ) -> httpx.Response:
        return await client.request(method, f"/v1/sources{path}", headers=who, json=body)

    webhook = {"name": "Renamed", "connectionKind": "webhook", "status": "disconnected"}
    for method, path, body in [
        ("GET", f"/{source}", None),
        ("GET", f"/{source}/events", None),
        ("POST", f"/{source}/events/{event[0]['id']}/retry", None),
        ("POST", f"/{source}/test", None),
        ("PUT", f"/{source}", webhook),
        ("POST", f"/{source}/rotate-secret", None),
        ("GET", f"/{source}/imports", None),
        ("GET", f"/{source}/embed", None),
        ("GET", f"/{key_source}/keys", None),
        ("POST", f"/{key_source}/keys", {"name": "Mine", "scopes": ["leads:ingest"]}),
        ("DELETE", f"/{key_source}/keys/{key[0]['id']}", None),
    ]:
        refused = await call(desk, method, path, body)
        assert refused.status_code == 404, (method, path, refused.text)

    # The list and its totals hold their workspaces only; a shared source counts Sales' lead.
    listed = {s["id"]: s for s in (await call(desk, "GET", "")).json()}
    assert set(listed) == {shared_source}
    assert listed[shared_source]["capturedLeads"] == 1
    metrics = (await call(desk, "GET", "/metrics")).json()
    assert (metrics["activeSources"], metrics["totalLeadsCaptured"]) == (1, 1)
    # The owner's count has both: Exports' own lead, and the shared one filed in both workspaces.
    owners = (await call(owner.headers, "GET", "/metrics")).json()
    assert owners["totalLeadsCaptured"] == 3

    # A shared source is read but not changed; nothing new is filed in Exports.
    assert (await call(desk, "GET", f"/{shared_source}")).status_code == 200
    for method, path, body in [
        ("PUT", f"/{shared_source}", {**webhook, "preset": "make"}),
        ("POST", f"/{shared_source}/rotate-secret", None),
    ]:
        refused = await call(desk, method, path, body)
        assert refused.status_code == 403, (method, path, refused.text)
        assert refused.json()["error"]["code"] == "shared_connection"
    made = await call(desk, "POST", "", {"name": "Mine", "crmId": int(exports)})
    assert made.status_code == 422 and made.json()["error"]["code"] == "invalid_crm"
    # The refusal says why, and is the same for a workspace that does not exist (T-crm-sales-186).
    assert made.json()["error"]["message"].startswith("You don't work in that CRM workspace.")
    unknown = await call(desk, "POST", "", {"name": "Mine", "crmId": int(exports) + 100_000})
    assert unknown.status_code == 422
    assert unknown.json()["error"]["message"] == made.json()["error"]["message"]
    mine = await call(desk, "POST", "", {"name": "Mine", "crmId": int(sales)})
    assert mine.status_code == 201, mine.text
    moved = await call(
        desk, "PUT", f"/{mine.json()['id']}", {**webhook, "status": "connected", "crmId": exports}
    )
    assert moved.status_code == 422 and moved.json()["error"]["code"] == "invalid_crm"

    # Exports' sources still take leads; Rohan, in both, manages all of them.
    sent = await send(client, private, {"event_id": "s9", "phone": "9876500009"})
    assert sent.status_code == 200, sent.text
    assert (await call(rohan, "GET", f"/{source}/embed")).status_code == 422
    made_key = await call(rohan, "POST", f"/{key_source}/keys", {"name": "Rohan's"})
    assert made_key.status_code == 201, made_key.text
    renamed = await call(rohan, "PUT", f"/{shared_source}", {**webhook, "preset": "make"})
    assert renamed.status_code == 200, renamed.text


async def test_numbers_are_managed_only_inside_the_crm_workspaces_a_person_may_use(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A WhatsApp number files its chats in one workspace: outside it the number is not found
    for changes, connecting it again is refused, and its chats are not moved into a workspace
    the person may not use."""
    from janus_api.whatsapp import meta

    async def phones(method: str, path: str, token: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "data": [
                {"id": pid, "display_phone_number": f"+91 {pid}", "verified_name": "Shop"}
                for pid in ("555555555", "666666666")
            ]
        }

    monkeypatch.setattr(meta, "request", phones)
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    rohan, desk = await _desk(client, mailbox, owner, exports)

    async def number(who: dict[str, str], phone_id: str, label: str) -> httpx.Response:
        return await client.put(
            "/v1/whatsapp/connection",
            headers=who,
            json={
                "wabaId": "987654321",
                "phoneNumberId": phone_id,
                "accessToken": "number-token-from-meta",
                "appSecret": "app-secret-of-meta",
                "label": label,
            },
        )

    made = await number(owner.headers, "555555555", "Exports line")
    assert made.status_code == 200, made.text
    export_line = made.json()["id"]
    moved = await client.put(
        f"/v1/whatsapp/routing?number_id={export_line}",
        headers=owner.headers,
        json={"crmId": int(exports)},
    )
    assert moved.status_code == 200 and moved.json()["crmId"] == exports, moved.text
    made = await number(owner.headers, "666666666", "Sales line")
    assert made.status_code == 200, made.text
    sales_line = made.json()["id"]
    body: dict[str, Any] = {"crmId": None}

    numbers = f"/v1/whatsapp/numbers/{export_line}"
    for method, path, payload in [
        ("PATCH", numbers, {"label": "Renamed"}),
        ("PATCH", numbers, {"isDefault": True}),
        ("DELETE", numbers, None),
        ("POST", f"{numbers}/health", None),
        ("PUT", f"/v1/whatsapp/routing?number_id={export_line}", body),
    ]:
        refused = await client.request(method, path, headers=desk, json=payload)
        assert refused.status_code == 404, (method, path, refused.text)
    again = await number(desk, "555555555", "Mine now")
    assert again.status_code == 403 and again.json()["error"]["code"] == "shared_connection"

    # Their own workspace's number is theirs to manage, but its chats stay out of Exports.
    renamed = await client.patch(
        f"/v1/whatsapp/numbers/{sales_line}", headers=desk, json={"label": "Front desk"}
    )
    assert renamed.status_code == 200, renamed.text
    into = await client.put(
        f"/v1/whatsapp/routing?number_id={sales_line}",
        headers=desk,
        json={**body, "crmId": int(exports)},
    )
    assert into.status_code == 422 and into.json()["error"]["code"] == "invalid_crm"

    # Nothing changed on the Exports line; Rohan manages it.
    kept = (await client.get(numbers.replace(f"/{export_line}", ""), headers=owner.headers)).json()
    line = next(n for n in kept if n["id"] == export_line)
    assert (line["label"], line["status"]) == ("Exports line", "available")
    renamed = await client.patch(numbers, headers=rohan, json={"label": "Exports"})
    assert renamed.status_code == 200, renamed.text
    routed = await client.get(f"/v1/whatsapp/routing?number_id={export_line}", headers=rohan)
    assert routed.json()["crmId"] == exports
