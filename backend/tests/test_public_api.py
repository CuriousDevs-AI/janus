"""The public REST API (/public/v1) and company API keys (Business → Developers)."""

from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.core.config import get_settings
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup


async def _key(
    client: httpx.AsyncClient, owner: Account, scopes: list[str], name: str = "ERP"
) -> str:
    made = await client.post(
        "/v1/developers/keys", headers=owner.headers, json={"name": name, "scopes": scopes}
    )
    assert made.status_code == 201, made.text
    body = made.json()
    assert body["key"].startswith("janus_sk_") and body["prefix"] == body["key"][:16]
    return str(body["key"])


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def _lead(client: httpx.AsyncClient, key: str, phone: str, **extra: Any) -> httpx.Response:
    return await client.post(
        "/public/v1/leads",
        headers=_auth(key),
        json={"name": f"Buyer {phone[-4:]}", "phone": phone, "requirement": "Steel pipes", **extra},
    )


async def test_scopes_pages_and_audit(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    reader = await _key(client, owner, ["leads:read"], "Reports")
    writer = await _key(client, owner, ["leads:read", "leads:write"], "Tally sync")

    # The secret is never shown again; only the prefix is listed.
    listed = (await client.get("/v1/developers/keys", headers=owner.headers)).json()
    assert {k["name"] for k in listed} == {"Reports", "Tally sync"}
    assert all("key" not in k for k in listed)
    async with admin_engine.connect() as connection:
        stored = (await connection.execute(text("SELECT key_hash FROM developer_keys"))).all()
    assert all(row.key_hash not in (reader, writer) and len(row.key_hash) == 64 for row in stored)

    # A read key cannot write, nor read another area.
    refused = await _lead(client, reader, "+919811100001")
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "insufficient_scope"
    other_area = await client.get("/public/v1/deals", headers=_auth(writer))
    assert other_area.status_code == 403

    for i in range(3):
        made = await _lead(client, writer, f"+91981110000{i + 2}")
        assert made.status_code == 201, made.text
        assert made.json()["source"] == "api"
    # A retry with the same Idempotency-Key returns the first lead.
    first = await client.post(
        "/public/v1/leads",
        headers={**_auth(writer), "Idempotency-Key": "order-77"},
        json={"name": "Once", "phone": "+919811100009"},
    )
    again = await client.post(
        "/public/v1/leads",
        headers={**_auth(writer), "Idempotency-Key": "order-77"},
        json={"name": "Once", "phone": "+919811100009"},
    )
    assert first.status_code == 201 and again.status_code == 200
    assert first.json()["id"] == again.json()["id"]

    page = (await client.get("/public/v1/leads?limit=3", headers=_auth(reader))).json()
    assert len(page["data"]) == 3 and page["nextCursor"]
    rest = (
        await client.get(
            f"/public/v1/leads?limit=3&cursor={page['nextCursor']}", headers=_auth(reader)
        )
    ).json()
    assert len(rest["data"]) == 1 and rest["nextCursor"] is None
    seen = {row["id"] for row in page["data"] + rest["data"]}
    assert len(seen) == 4
    bad = await client.get("/public/v1/leads?cursor=nonsense!", headers=_auth(reader))
    assert bad.status_code == 422

    lead_id = page["data"][0]["id"]
    one = await client.get(f"/public/v1/leads/{lead_id}", headers=_auth(reader))
    assert one.status_code == 200 and one.json()["id"] == lead_id
    changed = await client.patch(
        f"/public/v1/leads/{lead_id}", headers=_auth(writer), json={"stage": "contacted"}
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["stage"] == "contacted"
    assert changed.json()["contactName"] == one.json()["contactName"]  # fields not sent are kept

    # The audit log says the key did it, not the person who made the key.
    events = await client.get("/v1/audit/events?limit=100", headers=owner.headers)
    assert events.status_code == 200, events.text
    rows = events.json()["events"]
    by_key = [row for row in rows if row["action"] in ("api.lead_created", "api.lead_updated")]
    assert by_key and all(row["who"] == "API key Tally sync" for row in by_key)
    captured = [row for row in rows if row["action"] == "lead.captured"]
    assert captured and all(row["who"] == "API key Tally sync" for row in captured)


async def test_revoked_and_expired_keys_are_refused(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    key = await _key(client, owner, ["customers:read", "customers:write"])
    assert (await client.get("/public/v1/customers", headers=_auth(key))).status_code == 200

    made = await client.post(
        "/public/v1/customers",
        headers=_auth(key),
        json={"name": "Sharma Textiles", "phone": "+919822200001"},
    )
    assert made.status_code == 201, made.text
    customer_id = made.json()["id"]
    patched = await client.patch(
        f"/public/v1/customers/{customer_id}", headers=_auth(key), json={"company": "Sharma & Sons"}
    )
    assert patched.status_code == 200 and patched.json()["company"] == "Sharma & Sons"

    async with admin_engine.begin() as connection:
        await connection.execute(
            text("UPDATE developer_keys SET expires_at = now() - interval '1 minute'")
        )
    expired = await client.get("/public/v1/customers", headers=_auth(key))
    assert expired.status_code == 401 and expired.json()["error"]["code"] == "invalid_api_key"

    fresh = await _key(client, owner, ["customers:read"], "Fresh")
    listed = (await client.get("/v1/developers/keys", headers=owner.headers)).json()
    fresh_id = next(k["id"] for k in listed if k["name"] == "Fresh")
    assert {k["status"] for k in listed} == {"active", "expired"}
    revoked = await client.post(f"/v1/developers/keys/{fresh_id}/revoke", headers=owner.headers)
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    assert (await client.get("/public/v1/customers", headers=_auth(fresh))).status_code == 401
    # Not a key at all, or a sign-in token instead of a key.
    assert (await client.get("/public/v1/customers")).status_code == 401
    assert (await client.get("/public/v1/customers", headers=owner.headers)).status_code == 401


async def test_keys_never_reach_another_company(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    first = await signup(client, mailbox, "first@example.com")
    second = await signup(client, mailbox, "second@example.com")
    key_a = await _key(client, first, ["leads:read", "leads:write", "deals:read", "deals:write"])
    key_b = await _key(client, second, ["leads:read", "leads:write"])
    theirs = (await _lead(client, key_b, "+919833300001")).json()
    mine = (await _lead(client, key_a, "+919833300002")).json()

    assert (
        await client.get(f"/public/v1/leads/{theirs['id']}", headers=_auth(key_a))
    ).status_code == 404
    patched = await client.patch(
        f"/public/v1/leads/{theirs['id']}", headers=_auth(key_a), json={"stage": "contacted"}
    )
    assert patched.status_code == 404
    listed = (await client.get("/public/v1/leads", headers=_auth(key_a))).json()["data"]
    assert [row["id"] for row in listed] == [mine["id"]]
    # Nor can one company see or revoke another's keys.
    assert [
        k["name"] for k in (await client.get("/v1/developers/keys", headers=second.headers)).json()
    ] == ["ERP"]
    first_keys = (await client.get("/v1/developers/keys", headers=first.headers)).json()
    revoke = await client.post(
        f"/v1/developers/keys/{first_keys[0]['id']}/revoke", headers=second.headers
    )
    assert revoke.status_code == 404

    # Deals: made from one's own lead only, and changed field by field.
    refused = await client.post(
        "/public/v1/deals",
        headers=_auth(key_a),
        json={"leadId": theirs["id"], "name": "Pipes", "amount": "50000"},
    )
    assert refused.status_code == 404
    deal = await client.post(
        "/public/v1/deals",
        headers=_auth(key_a),
        json={"leadId": mine["id"], "name": "Pipes order", "amount": "125000.50"},
    )
    assert deal.status_code == 201, deal.text
    moved = await client.patch(
        f"/public/v1/deals/{deal.json()['id']}", headers=_auth(key_a), json={"stage": "won"}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["stage"] == "won" and moved.json()["name"] == "Pipes order"
    deals_page = (await client.get("/public/v1/deals?status=won", headers=_auth(key_a))).json()
    assert [d["id"] for d in deals_page["data"]] == [deal.json()["id"]]


async def test_only_admins_manage_keys_and_a_key_follows_its_maker(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    refused = await client.post(
        "/v1/developers/keys", headers=agent, json={"name": "Mine", "scopes": ["leads:read"]}
    )
    assert refused.status_code == 403
    assert (await client.get("/v1/developers/webhooks", headers=agent)).status_code == 403

    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    made = await client.post(
        "/v1/developers/keys", headers=admin, json={"name": "Admin key", "scopes": ["leads:read"]}
    )
    assert made.status_code == 201, made.text
    key = made.json()["key"]
    assert (await client.get("/public/v1/leads", headers=_auth(key))).status_code == 200

    # The admin leaves: the key they made stops working.
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    admin_row = next(m for m in members if m["email"] == "admin@example.com")
    removed = await client.patch(
        f"/v1/members/{admin_row['id']}", headers=owner.headers, json={"status": "disabled"}
    )
    assert removed.status_code == 200, removed.text
    left = await client.get("/public/v1/leads", headers=_auth(key))
    assert left.status_code == 401 and left.json()["error"]["code"] == "api_key_owner_left"


async def test_rate_limit_and_openapi(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    key = await _key(client, owner, ["leads:read"])
    monkeypatch.setattr(get_settings(), "developer_api_per_minute", 2)
    assert (await client.get("/public/v1/leads", headers=_auth(key))).status_code == 200
    assert (await client.get("/public/v1/leads", headers=_auth(key))).status_code == 200
    limited = await client.get("/public/v1/leads", headers=_auth(key))
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "rate_limited"

    spec = await client.get("/public/v1/openapi.json")
    assert spec.status_code == 200
    paths = spec.json()["paths"]
    assert {"/leads", "/leads/{lead_id}", "/deals", "/customers/{customer_id}"} <= set(paths)
    # Only the public surface: no in-app route is in this document.
    assert not any(path.startswith("/v1/") for path in paths)
    assert (await client.get("/public/v1/docs")).status_code == 200
    overview = (await client.get("/v1/developers/overview", headers=owner.headers)).json()
    assert overview["baseUrl"].endswith("/public/v1") and overview["ratePerMinute"] == 2
