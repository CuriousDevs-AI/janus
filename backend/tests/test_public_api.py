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


async def test_a_key_never_does_more_than_its_maker_may_in_the_app(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Settings desk", "permissions": ["settings:manage", "leads:read_own"]},
    )
    assert role.status_code == 201, role.text
    desk = await accept_new(
        client, await invite(client, mailbox, owner, "desk@example.com", "Settings desk")
    )
    offered = (await client.get("/v1/developers/overview", headers=desk)).json()["scopes"]
    assert [s["id"] for s in offered] == [
        "leads:read",
        "deals:read",
        "customers:read",
        "tasks:read",
        "quotes:read",
    ]
    refused = await client.post(
        "/v1/developers/keys",
        headers=desk,
        json={"name": "Desk", "scopes": ["leads:read", "leads:write"]},
    )
    assert refused.status_code == 403 and "leads:write" in refused.json()["error"]["message"]
    made = await client.post(
        "/v1/developers/keys", headers=desk, json={"name": "Desk", "scopes": ["leads:read"]}
    )
    assert made.status_code == 201, made.text
    key = made.json()["key"]
    assert (await client.get("/public/v1/leads", headers=_auth(key))).status_code == 200

    # The role loses CRM access: the key it made is refused, and no new key may read leads.
    changed = await client.patch(
        f"/v1/roles/{role.json()['id']}",
        headers=owner.headers,
        json={"permissions": ["settings:manage"]},
    )
    assert changed.status_code == 200, changed.text
    now_refused = await client.get("/public/v1/leads", headers=_auth(key))
    assert now_refused.status_code == 403
    assert now_refused.json()["error"]["code"] == "insufficient_scope"
    assert (await client.get("/v1/developers/overview", headers=desk)).json()["scopes"] == []
    again = await client.post(
        "/v1/developers/keys", headers=desk, json={"name": "Desk 2", "scopes": ["leads:read"]}
    )
    assert again.status_code == 403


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


# --- Tasks, quotes and field access ---------------------------------------------------------------


async def _app_deal(client: httpx.AsyncClient, who: dict[str, str], tag: str) -> tuple[str, str]:
    """(lead id, deal id) made in the app, with one priced line on the deal."""
    lead = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": f"lead-{tag}"},
        json={
            "name": f"Ravi {tag}",
            "phone": f"+9198444{abs(hash(tag)) % 100000:05d}",
            "email": f"ravi.{tag}@buyer.example",
            "company": "Acme Traders",
        },
    )
    assert lead.status_code in (200, 201), lead.text
    deal = await client.post(
        f"/v1/leads/{lead.json()['id']}/deal",
        headers=who,
        json={"name": f"Order {tag}", "amount": "0", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    item = await client.post(
        f"/v1/deals/{deal.json()['id']}/items",
        headers=who,
        json={
            "description": "Steel racks",
            "quantity": "2",
            "unitPrice": "1000.00",
            "gstRate": 18,
            "hsn": "9403",
        },
    )
    assert item.status_code == 201, item.text
    return str(lead.json()["id"]), str(deal.json()["id"])


async def test_tasks_through_the_api(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    reader = await _key(client, owner, ["tasks:read"], "Calendar sync")
    writer = await _key(client, owner, ["tasks:read", "tasks:write"], "ERP")
    _lead_id, deal_id = await _app_deal(client, owner.headers, "t1")

    body = {
        "kind": "task",
        "subject": "Send revised rates",
        "dealId": deal_id,
        "dueAt": "2030-01-10T11:00:00+05:30",
        "priority": "high",
    }
    refused = await client.post("/public/v1/tasks", headers=_auth(reader), json=body)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "insufficient_scope"
    # Another area's scope does not reach tasks either.
    leads_only = await _key(client, owner, ["leads:read"], "Leads only")
    assert (await client.get("/public/v1/tasks", headers=_auth(leads_only))).status_code == 403

    headers = {**_auth(writer), "Idempotency-Key": "erp-task-1"}
    first = await client.post("/public/v1/tasks", headers=headers, json=body)
    again = await client.post("/public/v1/tasks", headers=headers, json=body)
    assert first.status_code == 201, first.text
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    reused = await client.post(
        "/public/v1/tasks", headers=headers, json={**body, "subject": "Something else"}
    )
    assert reused.status_code == 422 and reused.json()["error"]["code"] == "idempotency_key_reused"
    task = first.json()
    assert task["dealId"] == deal_id and task["assignedTo"] == str(owner.user_id)
    for day in (11, 12):
        made = await client.post(
            "/public/v1/tasks",
            headers=_auth(writer),
            json={**body, "subject": f"Visit {day}", "dueAt": f"2030-01-{day}T10:00:00+05:30"},
        )
        assert made.status_code == 201, made.text

    # Pages, due range and done filters.
    page = (await client.get("/public/v1/tasks?limit=2", headers=_auth(reader))).json()
    assert [t["subject"] for t in page["data"]] == ["Send revised rates", "Visit 11"]
    rest = (
        await client.get(
            f"/public/v1/tasks?limit=2&cursor={page['nextCursor']}", headers=_auth(reader)
        )
    ).json()
    assert [t["subject"] for t in rest["data"]] == ["Visit 12"] and rest["nextCursor"] is None
    ranged = (
        await client.get(
            "/public/v1/tasks?due_from=2030-01-11&due_to=2030-01-11", headers=_auth(reader)
        )
    ).json()
    assert [t["subject"] for t in ranged["data"]] == ["Visit 11"]
    by_deal = await client.get(f"/public/v1/tasks?deal_id={deal_id}", headers=_auth(reader))
    assert len(by_deal.json()["data"]) == 3
    bad = await client.get("/public/v1/tasks?cursor=nonsense", headers=_auth(reader))
    assert bad.status_code == 422

    changed = await client.patch(
        f"/public/v1/tasks/{task['id']}", headers=_auth(writer), json={"priority": "low"}
    )
    assert changed.status_code == 200 and changed.json()["priority"] == "low"
    assert changed.json()["subject"] == "Send revised rates"
    done = await client.post(
        f"/public/v1/tasks/{task['id']}/complete",
        headers=_auth(writer),
        json={"outcome": "completed", "note": "Sent on WhatsApp"},
    )
    assert done.status_code == 200, done.text
    assert done.json()["completedAt"] and done.json()["outcomeNote"] == "Sent on WhatsApp"
    twice = await client.post(f"/public/v1/tasks/{task['id']}/complete", headers=_auth(writer))
    assert twice.status_code == 409 and twice.json()["error"]["code"] == "already_completed"
    open_ones = (await client.get("/public/v1/tasks?done=false", headers=_auth(reader))).json()
    finished = (await client.get("/public/v1/tasks?done=true", headers=_auth(reader))).json()
    assert task["id"] not in {t["id"] for t in open_ones["data"]} and len(open_ones["data"]) == 2
    assert [t["id"] for t in finished["data"]] == [task["id"]]
    one = await client.get(f"/public/v1/tasks/{task['id']}", headers=_auth(reader))
    assert one.status_code == 200 and one.json()["completedAt"]

    async with admin_engine.connect() as db:
        actions = (
            (
                await db.execute(
                    text("SELECT action FROM audit_log WHERE action LIKE 'api.task_%' ORDER BY id")
                )
            )
            .scalars()
            .all()
        )
    assert actions == ["api.task_created"] * 3 + ["api.task_updated", "api.task_completed"]


async def test_quotes_through_the_api(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    from janus_api.core import blobstore

    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    owner = await signup(client, mailbox)
    reader = await _key(client, owner, ["quotes:read"], "Reports")
    writer = await _key(client, owner, ["quotes:read", "quotes:write"], "ERP")
    _lead_id, deal_id = await _app_deal(client, owner.headers, "q1")

    refused = await client.post(
        "/public/v1/quotes", headers=_auth(reader), json={"dealId": deal_id}
    )
    assert refused.status_code == 403
    headers = {**_auth(writer), "Idempotency-Key": "erp-quote-1"}
    body = {"dealId": deal_id, "sameState": True}
    first = await client.post("/public/v1/quotes", headers=headers, json=body)
    again = await client.post("/public/v1/quotes", headers=headers, json=body)
    assert first.status_code == 201, first.text
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    quote = first.json()
    assert quote["status"] == "draft" and quote["total"] == "2360.00"
    assert quote["cgst"] == "180.00" and quote["sgst"] == "180.00" and len(quote["items"]) == 1
    listed = (await client.get("/public/v1/quotes", headers=_auth(reader))).json()
    assert [q["id"] for q in listed["data"]] == [quote["id"]] and listed["nextCursor"] is None
    one = await client.get(f"/public/v1/quotes/{quote['id']}", headers=_auth(reader))
    assert one.status_code == 200 and one.json()["items"][0]["hsn"] == "9403"

    # Lines change; totals and GST are worked out again. A stale lockVersion is refused.
    line = {
        "description": "Steel racks, powder coated",
        "hsn": "9403",
        "unit": "NOS",
        "quantity": "3",
        "unitPrice": "1000.00",
        "discountKind": "pct",
        "discountValue": "10",
        "gstRate": "18",
    }
    stale = await client.patch(
        f"/public/v1/quotes/{quote['id']}",
        headers=_auth(writer),
        json={"lockVersion": quote["lockVersion"] + 5, "lines": [line]},
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_quote"
    edited = await client.patch(
        f"/public/v1/quotes/{quote['id']}", headers=_auth(writer), json={"lines": [line]}
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["taxable"] == "2700.00" and edited.json()["total"] == "3186.00"
    assert edited.json()["notes"] == quote["notes"]  # what was not sent is kept

    no_inbox = await client.post(
        f"/public/v1/quotes/{quote['id']}/send", headers=_auth(writer), json={}
    )
    assert no_inbox.status_code == 409 and no_inbox.json()["error"]["code"] == "no_email_inbox"
    send_headers = {**_auth(writer), "Idempotency-Key": "erp-send-1"}
    send_body = {"channel": "manual", "note": "Shared on the call"}
    sent = await client.post(
        f"/public/v1/quotes/{quote['id']}/send", headers=send_headers, json=send_body
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["quote"]["status"] == "sent" and "/q/" in sent.json()["link"]
    resent = await client.post(
        f"/public/v1/quotes/{quote['id']}/send", headers=send_headers, json=send_body
    )
    assert resent.status_code == 200 and resent.json()["link"] == sent.json()["link"]
    events = (await client.get(f"/v1/quotes/{quote['id']}/events", headers=owner.headers)).json()
    assert [e["kind"] for e in events].count("sent") == 1

    locked = await client.patch(
        f"/public/v1/quotes/{quote['id']}", headers=_auth(writer), json={"notes": "Later"}
    )
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "quote_not_draft"
    pdf = await client.get(f"/public/v1/quotes/{quote['id']}/pdf", headers=_auth(reader))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert pdf.headers["content-type"] == "application/pdf"

    # Another company's key reaches none of it.
    other = await signup(client, mailbox, "other@example.com")
    theirs = await _key(client, other, ["quotes:read", "quotes:write", "tasks:read"], "Theirs")
    path = f"/public/v1/quotes/{quote['id']}"
    assert (await client.get(path, headers=_auth(theirs))).status_code == 404
    assert (await client.get(path + "/pdf", headers=_auth(theirs))).status_code == 404
    assert (
        await client.post(path + "/send", headers=_auth(theirs), json={"channel": "manual"})
    ).status_code == 404
    assert (
        await client.post("/public/v1/quotes", headers=_auth(theirs), json={"dealId": deal_id})
    ).status_code == 404
    assert (await client.get("/public/v1/quotes", headers=_auth(theirs))).json()["data"] == []
    assert (await client.get("/public/v1/tasks", headers=_auth(theirs))).json()["data"] == []
    async with admin_engine.connect() as db:
        kept = (
            await db.execute(text("SELECT action, status_code FROM developer_idempotency"))
        ).all()
    assert sorted((row.action, row.status_code) for row in kept) == [
        ("quote.create", 201),
        ("quote.send", 200),
    ]


async def test_a_key_follows_its_makers_field_access(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    scopes = [
        "leads:read",
        "leads:write",
        "deals:read",
        "deals:write",
        "customers:read",
        "tasks:read",
        "quotes:read",
        "quotes:write",
    ]
    made = await client.post(
        "/v1/developers/keys", headers=admin, json={"name": "Admin key", "scopes": scopes}
    )
    assert made.status_code == 201, made.text
    key = made.json()["key"]
    owners_key = await _key(client, owner, ["leads:read", "deals:read", "customers:read"])
    _lead_id, deal_id = await _app_deal(client, owner.headers, "f1")
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    admin_role = next(r["id"] for r in roles if r["name"] == "admin")
    saved = await client.put(
        f"/v1/field-access/{admin_role}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden", "email": "read"}},
    )
    assert saved.status_code == 200, saved.text

    leads = (await client.get("/public/v1/leads", headers=_auth(key))).json()["data"]
    assert leads and all("phone" not in row and "email" in row for row in leads)
    lead = (await client.get(f"/public/v1/leads/{leads[0]['id']}", headers=_auth(key))).json()
    assert "phone" not in lead and lead["contactName"]
    deal = (await client.get(f"/public/v1/deals/{deal_id}", headers=_auth(key))).json()
    assert "amount" not in deal and deal["name"] == "Order f1"
    deals_page = (await client.get("/public/v1/deals", headers=_auth(key))).json()["data"]
    assert deals_page and all("amount" not in row for row in deals_page)
    customers = (await client.get("/public/v1/customers", headers=_auth(key))).json()["data"]
    assert customers and all("phone" not in row for row in customers)
    customer = (
        await client.get(f"/public/v1/customers/{customers[0]['contactId']}", headers=_auth(key))
    ).json()
    assert "phone" not in customer and customer["name"]
    # A read-only or hidden field cannot be changed through the key either.
    blocked = await client.patch(
        f"/public/v1/leads/{lead['id']}", headers=_auth(key), json={"email": "new@buyer.example"}
    )
    assert blocked.status_code == 403 and blocked.json()["error"]["code"] == "field_read_only"
    blocked_deal = await client.patch(
        f"/public/v1/deals/{deal_id}", headers=_auth(key), json={"amount": "999.00"}
    )
    assert blocked_deal.status_code == 403
    renamed = await client.patch(
        f"/public/v1/deals/{deal_id}", headers=_auth(key), json={"name": "Order f1, revised"}
    )
    assert renamed.status_code == 200, renamed.text
    assert "amount" not in renamed.json() and renamed.json()["name"] == "Order f1, revised"

    # Quotes: totals and the customer's phone are left out, and the PDF is refused.
    quote = await client.post(
        "/public/v1/quotes", headers=_auth(key), json={"dealId": deal_id, "sameState": True}
    )
    assert quote.status_code == 201, quote.text
    body = quote.json()
    assert "total" not in body and "phone" not in body["billTo"] and body["items"]
    assert "unitPrice" not in body["items"][0]
    pdf = await client.get(f"/public/v1/quotes/{body['id']}/pdf", headers=_auth(key))
    assert pdf.status_code == 403 and pdf.json()["error"]["code"] == "field_hidden"

    # The Owner's key is not touched by the admin role's rules.
    full = (await client.get(f"/public/v1/deals/{deal_id}", headers=_auth(owners_key))).json()
    assert "amount" in full
    full_leads = (await client.get("/public/v1/leads", headers=_auth(owners_key))).json()["data"]
    assert full_leads and all("phone" in row for row in full_leads)
