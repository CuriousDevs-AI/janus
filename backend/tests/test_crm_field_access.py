"""Field-level security on CRM records: a role's fields set to Read only or Hidden, enforced on the
server for lists, details, exports, AI tools, chat answers and changes; the Owner and other roles
unaffected; one company's choice never reaches another."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.crm.field_security import ASK_AGAIN
from tests.conftest import Mailbox
from tests.helpers import accept_new, api_routes, invite, signup

H = dict[str, str]


async def _lead(client: httpx.AsyncClient, who: H, name: str, phone: str) -> dict[str, Any]:
    made = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": f"{name}-{phone}"},
        json={"name": name, "phone": phone, "email": f"{name.lower()}@shop.in"},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def _deal(client: httpx.AsyncClient, who: H, lead: str, amount: str) -> dict[str, Any]:
    made = await client.post(
        f"/v1/leads/{lead}/deal",
        headers=who,
        json={"name": "Loom order", "amount": amount, "stage": "new"},
    )
    assert made.status_code == 200, made.text
    return dict(made.json())


async def _role_id(client: httpx.AsyncClient, who: H, name: str) -> str:
    listed = await client.get("/v1/field-access", headers=who)
    assert listed.status_code == 200, listed.text
    return next(r["id"] for r in listed.json()["roles"] if r["name"] == name)


async def test_hidden_and_read_only_fields_are_enforced_on_the_server(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "manager@example.com", "manager")
    )
    lead = await _lead(client, rep, "Asha", "9876543210")
    deal = await _deal(client, rep, lead["id"], "45000.00")
    mine = await _lead(client, manager, "Bhavna", "9876501234")
    managers_deal = await _deal(client, manager, mine["id"], "72000.00")

    # Until an admin chooses, everyone sees and edits everything.
    assert (await client.get(f"/v1/deals/{deal['id']}", headers=rep)).json()["amount"] == (
        "45000.00"
    )
    me = (await client.get("/v1/field-access/me", headers=rep)).json()["fields"]
    assert set(me.values()) == {"edit"} and "amount" in me

    # Only someone with the Roles permission sets field access, and never the Owner's.
    agent_role = await _role_id(client, owner.headers, "agent")
    owner_role = await _role_id(client, owner.headers, "owner")
    assert (await client.get("/v1/field-access", headers=rep)).status_code == 403
    assert (
        await client.put(f"/v1/field-access/{agent_role}", headers=rep, json={"fields": {}})
    ).status_code == 403
    assert (
        await client.put(
            f"/v1/field-access/{owner_role}",
            headers=owner.headers,
            json={"fields": {"amount": "hidden"}},
        )
    ).status_code == 422
    assert (
        await client.put(
            f"/v1/field-access/{agent_role}",
            headers=owner.headers,
            json={"fields": {"salary": "hidden"}},
        )
    ).status_code == 422
    saved = await client.put(
        f"/v1/field-access/{agent_role}",
        headers=owner.headers,
        json={"fields": {"amount": "hidden", "phone": "read", "owner": "read"}},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["fields"]["amount"] == "hidden"
    assert saved.json()["fields"]["phone"] == "read"
    async with admin_engine.begin() as db:
        logged = await db.scalar(
            text(
                "SELECT details->>'fields' FROM audit_log"
                " WHERE action = 'role.field_access_changed'"
            )
        )
    assert logged is not None and "Deal value: hidden" in logged
    me = (await client.get("/v1/field-access/me", headers=rep)).json()["fields"]
    assert me["amount"] == "hidden" and me["phone"] == "read" and me["email"] == "edit"

    # List, detail, 360 view, board and line items: the value is gone, the rest is there.
    listed = (await client.get("/v1/deals", headers=rep)).json()
    assert listed and all("amount" not in d for d in listed) and listed[0]["name"] == "Loom order"
    detail = (await client.get(f"/v1/deals/{deal['id']}", headers=rep)).json()
    assert "amount" not in detail and detail["phone"]
    view = (await client.get(f"/v1/leads/{lead['id']}/detail", headers=rep)).json()
    assert "amount" not in view["deal"] and view["lead"]["phone"]
    board = (await client.get("/v1/deals/board", headers=rep)).json()
    assert all("amount" not in row and "unassignedAmount" not in row for row in board)
    customers = (await client.get("/v1/customers", headers=rep)).json()
    assert customers and all("dealValue" not in row for row in customers)
    assert "45000" not in (await client.get("/v1/deals", headers=rep)).text
    summary = (await client.get("/v1/customers/summary", headers=rep)).json()
    assert "openDealValue" not in summary and summary["openDeals"] >= 1
    # A task subject that carries the value (as automations write them) loses the figure.
    task = await client.post(
        "/v1/activities",
        headers=rep,
        json={"kind": "task", "subject": "Collect advance (₹45,000)", "leadId": lead["id"]},
    )
    assert task.status_code == 201, task.text
    assert "45,000" not in task.text and "Collect advance" in task.json()["subject"]
    assert "45,000" not in (await client.get("/v1/activities", headers=rep)).text
    assert "₹45,000" in (await client.get("/v1/activities?scope=all", headers=owner.headers)).text

    # The export leaves the column out.
    exported = await client.get("/v1/crm/exports/deals?format=csv", headers=rep)
    assert exported.status_code == 200, exported.text
    assert "Value" not in exported.text.splitlines()[0] and "45000" not in exported.text
    assert "Loom order" in exported.text

    # A hidden or read-only field cannot be changed; the rest of the record can.
    changed = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=rep,
        json={"name": "Loom order", "amount": "99.00", "stage": "new", "version": 1},
    )
    assert changed.status_code == 403, changed.text
    assert changed.json()["error"]["code"] == "field_read_only"
    renamed = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=rep,
        json={"name": "Loom order (2 units)", "stage": "new", "version": 1},
    )
    assert renamed.status_code == 200, renamed.text
    assert "amount" not in renamed.json()
    seen_by_owner = (await client.get(f"/v1/deals/{deal['id']}", headers=owner.headers)).json()
    assert seen_by_owner["amount"] == "45000.00"
    assert seen_by_owner["name"] == "Loom order (2 units)"
    open_lead = await _lead(client, rep, "Kiran", "9811100011")
    refused = await client.patch(
        f"/v1/leads/{open_lead['id']}", headers=rep, json={"phone": "9123456780"}
    )
    assert refused.status_code == 403 and "phone number" in refused.json()["error"]["message"]
    same = await client.patch(
        f"/v1/leads/{open_lead['id']}",
        headers=rep,
        json={"phone": open_lead["phone"], "requirement": "Two looms"},
    )
    assert same.status_code == 200, same.text
    assert same.json()["phone"] and same.json()["requirement"] == "Two looms"
    email = await client.patch(
        f"/v1/leads/{open_lead['id']}", headers=rep, json={"email": "kiran@weave.in"}
    )
    assert email.status_code == 200, email.text

    # The AI tools read the same: no value for the model.
    from janus_api.auth.service import authenticate
    from janus_api.core.db import session_factory
    from janus_api.crm import ai_actions as acts
    from janus_api.crm import ai_agent
    from janus_api.crm import field_security as fs

    token = rep["Authorization"].removeprefix("Bearer ")
    async with session_factory()() as db, db.begin():
        actor = await authenticate(db, token)
        policy = await fs.policy_for(db, actor)
        asker = await acts.asker_for(db, actor)
        with fs.use(policy):
            tool = await ai_agent._call(
                db,
                None,  # type: ignore[arg-type]
                asker,
                "list_records",
                {"kind": "deal"},
                ai_agent._Work(""),
            )
            one = await ai_agent._call(
                db,
                None,  # type: ignore[arg-type]
                asker,
                "get_record",
                {"kind": "deal", "id": int(deal["id"])},
                ai_agent._Work(""),
            )
        assert tool["records"] and all("amount" not in r for r in tool["records"])
        assert "amount" not in one and one["label"]
        # Outside any rule (the Owner) the same tool shows it.
        with fs.use(fs.OPEN):
            full = await ai_agent._call(
                db,
                None,  # type: ignore[arg-type]
                asker,
                "list_records",
                {"kind": "deal"},
                ai_agent._Work(""),
            )
        assert full["records"][0]["amount"] == "45000.00"

    # A chat answer never states the hidden figure, nor shows it in its report.
    answer = await client.post(
        "/v1/crm/analytics/assistant",
        headers=rep,
        json={"question": "pipeline by stage with values"},
    )
    assert answer.status_code == 200, answer.text
    assert "45,000" not in answer.text and "45000" not in answer.text
    report = answer.json().get("report")
    if report:
        assert all(c["type"] != "money" for c in report["columns"])

    # The manager's role has no rules: unaffected. The Owner sees everything.
    assert (await client.get(f"/v1/deals/{managers_deal['id']}", headers=manager)).json()[
        "amount"
    ] == "72000.00"
    assert (await client.get("/v1/field-access/me", headers=manager)).json()["fields"][
        "amount"
    ] == "edit"
    moved = await client.put(
        f"/v1/deals/{managers_deal['id']}",
        headers=manager,
        json={"name": "Loom order", "amount": "75000.00", "stage": "new", "version": 1},
    )
    assert moved.status_code == 200 and moved.json()["amount"] == "75000.00"
    owners = (await client.get("/v1/deals", headers=owner.headers)).json()
    assert {d["amount"] for d in owners} == {"45000.00", "75000.00"}

    # Winning the deal writes "Deal won" on the customer's journey, without the value for this role.
    won = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=rep,
        json={"name": "Loom order (2 units)", "stage": "won", "version": 2},
    )
    assert won.status_code == 200, won.text
    contact = customers[0]["contactId"]
    journey = (await client.get(f"/v1/contacts/{contact}/journey", headers=rep)).json()
    won_event = next(e for e in journey if e["action"] == "deal.won")
    assert "45" not in won_event["detail"], won_event
    seen = (await client.get(f"/v1/contacts/{contact}/journey", headers=owner.headers)).json()
    assert next(e for e in seen if e["action"] == "deal.won")["detail"] == "Amount: ₹45,000"
    # Back to Edit: the value returns.
    await client.put(
        f"/v1/field-access/{agent_role}",
        headers=owner.headers,
        json={"fields": {"amount": "edit", "phone": "edit", "owner": "edit"}},
    )
    assert (await client.get(f"/v1/deals/{deal['id']}", headers=rep)).json()["amount"] == (
        "45000.00"
    )


async def test_one_companys_field_access_never_reaches_another(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    first = await signup(client, mailbox)
    second = await signup(client, mailbox, "other@example.com")
    rep_a = await accept_new(client, await invite(client, mailbox, first, "a@example.com"))
    rep_b = await accept_new(client, await invite(client, mailbox, second, "b@example.com"))
    agent = await _role_id(client, first.headers, "agent")
    made = await client.post(
        "/v1/roles",
        headers=first.headers,
        json={"name": "Field sales", "permissions": ["leads:read_own", "leads:write"]},
    )
    assert made.status_code == 201, made.text
    custom = made.json()["id"]
    assert (
        await client.put(
            f"/v1/field-access/{agent}",
            headers=first.headers,
            json={"fields": {"amount": "hidden", "email": "hidden"}},
        )
    ).status_code == 200

    # The built-in Agent role in the other company keeps everything.
    lead_b = await _lead(client, rep_b, "Chetan", "9811122233")
    deal_b = await _deal(client, rep_b, lead_b["id"], "12000.00")
    assert (await client.get(f"/v1/deals/{deal_b['id']}", headers=rep_b)).json()["amount"] == (
        "12000.00"
    )
    assert (await client.get(f"/v1/leads/{lead_b['id']}", headers=rep_b)).json()["email"]
    theirs = await _role_id(client, second.headers, "agent")
    assert theirs == agent  # the same built-in role, set apart by company
    listed = (await client.get("/v1/field-access", headers=second.headers)).json()
    theirs_row = next(r for r in listed["roles"] if r["id"] == agent)
    assert all(v == "edit" for v in theirs_row["fields"].values())
    # Another company's own role is not found from here.
    assert all(r["id"] != custom for r in listed["roles"])
    assert (
        await client.put(
            f"/v1/field-access/{custom}",
            headers=second.headers,
            json={"fields": {"amount": "hidden"}},
        )
    ).status_code == 404

    lead_a = await _lead(client, rep_a, "Deepa", "9822233344")
    deal_a = await _deal(client, rep_a, lead_a["id"], "8000.00")
    assert "amount" not in (await client.get(f"/v1/deals/{deal_a['id']}", headers=rep_a)).json()
    assert "email" not in (await client.get(f"/v1/leads/{lead_a['id']}", headers=rep_a)).json()
    # Searching by a hidden email finds nothing.
    assert (await client.get("/v1/leads?q=deepa@shop", headers=rep_a)).json() == []

    # Row-level security: the rules are invisible from the other company's context.
    async with admin_engine.begin() as db:
        rows = await db.scalar(text("SELECT count(*) FROM crm_field_rules"))
    assert rows == 2
    from janus_api.core.db import session_factory
    from janus_api.core.tenancy import set_context

    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=second.tenant_id, user_id=second.user_id)
        assert await db.scalar(text("SELECT count(*) FROM crm_field_rules")) == 0


async def test_hidden_fields_stay_hidden_in_the_audit_log_sequences_and_janus_proposals(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, rep, "Lakshmi", "9876547701")
    await _deal(client, rep, lead["id"], "240000.00")
    admin_role = await _role_id(client, owner.headers, "admin")
    agent_role = await _role_id(client, owner.headers, "agent")

    async def rules(role: str, fields: dict[str, str]) -> None:
        put = await client.put(
            f"/v1/field-access/{role}", headers=owner.headers, json={"fields": fields}
        )
        assert put.status_code == 200, put.text

    # The audit log and its export: an Admin with Deal value hidden reads "Hidden".
    await rules(admin_role, {"amount": "hidden"})
    for who, shown in ((owner.headers, True), (admin, False)):
        page = await client.get("/v1/audit/events", headers=who, params={"area": "sales"})
        assert page.status_code == 200, page.text
        assert ("240000.00" in page.text) is shown, page.text
        exported = await client.get("/v1/audit/export", headers=who, params={"area": "sales"})
        assert exported.status_code == 200, exported.text
        assert ("240000.00" in exported.json()["csv"]) is shown
    created = next(e for e in page.json()["events"] if e["action"] == "deal.created")
    assert {"label": "Amount", "value": "Hidden"} in created["details"]

    # A sequence preview and the lead's name show nothing the rep's role hides.
    await rules(agent_role, {"phone": "hidden", "email": "hidden", "amount": "hidden"})
    made = await client.post(
        "/v1/sequences",
        headers=owner.headers,
        json={
            "name": "Welcome drip",
            "visibility": "company",
            "settings": {"windowStart": "00:00", "windowEnd": "23:59", "days": list(range(7))},
        },
    )
    assert made.status_code == 201, made.text
    call = {
        "kind": "call",
        "config": {
            "subject": "Call {{contact.first_name}} on {{contact.phone}}",
            "instructions": "Call {{contact.phone}} / {{contact.email}} about {{deal.value}}",
        },
    }
    previewed = await client.post(
        f"/v1/sequences/{made.json()['id']}/preview",
        headers=rep,
        json={"position": 0, "leadId": lead["id"], "steps": [call]},
    )
    assert previewed.status_code == 200, previewed.text
    body = previewed.json()
    assert body["body"] == "Call (phone hidden) / (email hidden) about ₹ (hidden)"
    assert "9876547701" not in previewed.text and "lakshmi@shop.in" not in previewed.text
    assert "2,40,000" not in previewed.text
    owners = await client.post(
        f"/v1/sequences/{made.json()['id']}/preview",
        headers=owner.headers,
        json={"position": 0, "leadId": lead["id"], "steps": [call]},
    )
    # Money in a message reads the Indian way, as everywhere else in Janus.
    assert owners.json()["body"].endswith("about ₹2,40,000"), owners.json()["body"]
    assert "+919876547701" in owners.json()["body"]

    # A read-only email is not offered as a Janus change, and an older card cannot change it.
    other = await _lead(client, rep, "Meena", "9876547702")
    ask = f"/v1/crm/ai/records/lead/{other['id']}/ask"
    await rules(agent_role, {"phone": "edit", "email": "edit", "amount": "edit"})
    offered = await client.post(
        ask, headers=rep, json={"question": "Change the email to meena.new@shop.in"}
    )
    assert offered.status_code == 200, offered.text
    assert offered.json()["proposals"], offered.text
    [card] = offered.json()["proposals"]
    await rules(agent_role, {"email": "read"})
    refused = await client.post(
        ask, headers=rep, json={"question": "Change the email to meena.other@shop.in"}
    )
    assert refused.status_code == 200, refused.text
    assert refused.json()["proposals"] == []
    assert "email" in refused.json()["answer"].lower()
    edited = await client.post(
        f"/v1/ai/actions/{card['id']}/approve",
        headers=rep,
        json={"payload": {"email": "meena.edited@shop.in"}},
    )
    assert edited.status_code == 403 and edited.json()["error"]["code"] == "field_read_only"
    approved = await client.post(f"/v1/ai/actions/{card['id']}/approve", headers=rep)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "failed"
    assert "email" in approved.json()["error"]
    after = await client.get(f"/v1/leads/{other['id']}", headers=owner.headers)
    assert after.json()["email"] == "meena@shop.in"


async def test_a_change_of_a_hidden_field_reads_hidden_in_the_audit_log_and_lead_history(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "email": "hidden"}},
    )
    assert put.status_code == 200, put.text
    lead = await _lead(client, owner.headers, "Gupta", "9811155501")
    changed = await client.patch(
        f"/v1/leads/{lead['id']}",
        headers=owner.headers,
        json={"name": "Gupta Steels", "phone": "+919811155502", "email": "new.buyer@example.com"},
    )
    assert changed.status_code == 200, changed.text
    values = ("9811155501", "9811155502", "gupta@shop.in", "new.buyer@example.com")

    for who, shown in ((owner.headers, True), (admin, False)):
        page = await client.get("/v1/audit/events", headers=who, params={"area": "sales"})
        exported = await client.get("/v1/audit/export", headers=who, params={"area": "sales"})
        history = await client.get(f"/v1/leads/{lead['id']}/events", headers=who)
        for answer in (page, exported, history):
            assert answer.status_code == 200, answer.text
            assert all((v in answer.text) is shown for v in values), answer.text
        updated = next(e for e in page.json()["events"] if e["action"] == "lead.updated")
        assert {"label": "To name", "value": "Gupta Steels"} in updated["details"]
        if not shown:
            assert {"label": "From phone", "value": "Hidden"} in updated["details"]
            assert {"label": "To email", "value": "Hidden"} in updated["details"]


def test_every_change_key_of_a_hidden_field_reads_hidden() -> None:
    from janus_api.crm.field_security import hide_details

    assigned = {"lead_id": 7, "owner_id": 3, "to_name": "Priya", "from_owner_id": 2}
    assert hide_details("lead.assigned", assigned, frozenset({"owner"})) == {
        "lead_id": 7,
        "owner_id": "Hidden",
        "to_name": "Hidden",
        "from_owner_id": "Hidden",
    }
    deal = {"deal_id": 4, "from_amount": "100", "to_amount": "200", "to_stage": "won"}
    assert hide_details("deal.updated", deal, frozenset({"amount"})) == {
        **deal,
        "from_amount": "Hidden",
        "to_amount": "Hidden",
    }
    assert hide_details("deal.updated", deal, frozenset()) == deal


def test_every_crm_router_applies_field_access() -> None:
    """A CRM route applies the asker's field access (FieldSecureRoute), or its path is listed here
    with why it does not need to."""
    import re

    from janus_api.crm.field_security import FieldSecureRoute
    from janus_api.main import app

    known_open = {
        r"/v1/field-access(/.*)?": "the field rules themselves, for whoever manages roles",
        r"/v1/crm/views(/.*)?": "saved filters: no record values",
        r"/v1/crm/report-builder/.*": "reports apply the asker's hidden fields in "
        "crm/report_builder.py",
        r"/v1/custom-objects(/manage(/removed)?|/\{key\}(/restore|/purge)?)?": "object "
        "definitions (names, fields, labels), not records; their records are secured",
        r"/v1/page-layouts/\{record_type\}": "which fields a record page shows, not their values",
        r"/v1/public/(quotes|email)/.*": "a customer's own quote, signature or tracked link, "
        "by its token: no signed-in asker with a role",
        r"/v1/notifications/unread": "the bell's counts and the customers waiting for a reply, "
        "whose chats read as the inbox shows them; no notification text",
        r"/v1/crm/lead-scoring(/\{key\}(/versions|/retrain)?)?": "scoring settings "
        "(settings:manage), not lead values; the preview of leads is secured",
    }
    crm = [
        (path, r)
        for path, r in api_routes(app.routes)
        if r.endpoint.__module__.startswith("janus_api.crm")
    ]
    # So the guard cannot pass by finding nothing, as it did while it read only app.routes.
    assert sum(isinstance(r, FieldSecureRoute) for _, r in crm) > 200, len(crm)
    plain = [path for path, r in crm if not isinstance(r, FieldSecureRoute)]
    unlisted = {p for p in plain if not any(re.fullmatch(k, p) for k in known_open)}
    assert not unlisted, sorted(unlisted)
    stale = [k for k in known_open if not any(re.fullmatch(k, p) for p in plain)]
    assert not stale, stale


async def test_a_hidden_lead_score_is_gone_under_every_name_and_the_preview_follows_access(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "score-lead"},
        json={"name": "Meera", "company": "Iyer 9123456789 Pvt", "email": "meera@shop.in"},
    )
    assert made.status_code == 201, made.text
    lead = made.json()["id"]
    named = {"score", "grade", "factors", "reasons", "rulesScore", "learnedScore"}
    mine = (await client.get(f"/v1/leads/{lead}/score", headers=owner.headers)).json()
    assert named <= set(mine) and mine["rulesScore"] == mine["score"]
    role = await _role_id(client, owner.headers, "admin")

    async def hide(fields: dict[str, str]) -> None:
        saved = await client.put(
            f"/v1/field-access/{role}", headers=owner.headers, json={"fields": fields}
        )
        assert saved.status_code == 200, saved.text

    async def preview(who: H) -> httpx.Response:
        return await client.post("/v1/crm/lead-scoring/company/preview", headers=who, json={})

    # Phone hidden: the preview's company reads as the leads list shows it.
    await hide({"phone": "hidden"})
    shown = (await preview(admin)).json()["leads"][0]
    assert "9123456789" not in shown["company"] and shown["company"].startswith("Iyer")
    assert shown["score"] == mine["score"]
    listed = (await client.get("/v1/leads", headers=admin)).json()
    assert shown["company"] == next(r["company"] for r in listed if r["id"] == lead)
    assert (await preview(owner.headers)).json()["leads"][0]["company"] == "Iyer 9123456789 Pvt"

    # Score hidden: no score under any name, and no preview of scores.
    await hide({"score": "hidden"})
    theirs = (await client.get(f"/v1/leads/{lead}/score", headers=admin)).json()
    assert not named & set(theirs) and theirs["leadId"] == lead
    refused = await preview(admin)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "field_hidden"
    assert "score" not in (await client.get("/v1/leads", headers=admin)).text.lower()
    assert (await preview(owner.headers)).json()["leads"][0]["score"] == mine["score"]
    again = (await client.get(f"/v1/leads/{lead}/score", headers=owner.headers)).json()
    assert named <= set(again)


async def test_a_hidden_lead_score_is_no_grade_filter_or_sort_in_the_list_total_or_export(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    lead = (await _lead(client, owner.headers, "Meera", "9123456789"))["id"]
    graded = (await client.get(f"/v1/leads/{lead}/score", headers=owner.headers)).json()["grade"]
    other = next(g for g in ("hot", "warm", "cold") if g != graded)
    role = await _role_id(client, owner.headers, "admin")
    saved = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"score": "hidden"}}
    )
    assert saved.status_code == 200, saved.text

    def ids(r: httpx.Response) -> list[str]:
        return [row["id"] for row in r.json()]

    # The Owner's grade filter narrows the list; the admin's is ignored, list and total alike.
    owners = await client.get(f"/v1/leads?grade={other}", headers=owner.headers)
    assert lead not in ids(owners)
    every = await client.get("/v1/leads", headers=admin)
    for query in (f"grade={other}", f"grade={graded}", "sort=score"):
        theirs = await client.get(f"/v1/leads?{query}", headers=admin)
        assert ids(theirs) == ids(every) and lead in ids(theirs), query
        assert theirs.headers["X-Total-Count"] == every.headers["X-Total-Count"], query

    # The export, and the audit line of what it was filtered by, say the same.
    exported = await client.get(f"/v1/crm/exports/leads?grade={other}", headers=admin)
    assert exported.status_code == 200 and "Meera" in exported.text
    async with admin_engine.connect() as conn:
        details = (
            await conn.execute(
                text(
                    "SELECT details FROM audit_log WHERE action = 'crm.exported'"
                    " ORDER BY id DESC LIMIT 1"
                )
            )
        ).scalar_one()
    assert "grade" not in details["filters"]


async def test_a_hidden_owner_stays_hidden_in_sequence_enrolments_and_previews(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, rep, "Lakshmi", "9876547711")
    call = {
        "kind": "call",
        "delayMinutes": 0,
        "config": {"subject": "Call for {{owner.name}}", "instructions": "{{owner.email}}"},
    }
    made = await client.post(
        "/v1/sequences",
        headers=owner.headers,
        json={
            "name": "Welcome drip",
            "visibility": "company",
            "settings": {"windowStart": "00:00", "windowEnd": "23:59", "days": list(range(7))},
        },
    )
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    put = await client.put(
        f"/v1/sequences/{sid}/steps", headers=owner.headers, json={"steps": [call]}
    )
    assert put.status_code == 200, put.text
    assert (await client.post(f"/v1/sequences/{sid}/activate", headers=owner.headers)).is_success
    enrolled = await client.post(
        f"/v1/sequences/{sid}/enrollments", headers=rep, json={"leadIds": [lead["id"]]}
    )
    assert enrolled.status_code == 200, enrolled.text
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'agent')}",
        headers=owner.headers,
        json={"fields": {"owner": "hidden"}},
    )
    assert put.status_code == 200, put.text

    preview = {"position": 0, "leadId": lead["id"], "steps": [call]}
    for who, shown in ((rep, False), (owner.headers, True)):
        mine = await client.get(f"/v1/leads/{lead['id']}/sequences", headers=who)
        page = await client.get(f"/v1/sequences/{sid}/enrollments", headers=who)
        [row] = mine.json()
        [item] = page.json()["items"]
        assert ("ownerName" in row and "ownerName" in item) is shown, (mine.text, page.text)
        assert ("ownerId" in row and "ownerId" in item) is shown
        seen = await client.post(f"/v1/sequences/{sid}/preview", headers=who, json=preview)
        assert seen.status_code == 200, seen.text
        assert ("rep@example.com" in seen.text) is shown, seen.text
        if not shown:
            assert seen.json()["body"] == "(owner hidden)"
            assert "(owner hidden)" in seen.json()["subject"]


async def test_a_hidden_owner_is_not_named_in_a_tasks_history(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, rep, "Meera", "9876547722")
    made = await client.post(
        "/v1/activities",
        headers=rep,
        json={"kind": "task", "subject": "Send swatches", "leadId": lead["id"], "done": False},
    )
    assert made.status_code == 201, made.text
    task = made.json()["id"]
    done = await client.post(
        f"/v1/activities/{task}/complete", headers=rep, json={"outcome": "connected"}
    )
    assert done.status_code == 200, done.text
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'agent')}",
        headers=owner.headers,
        json={"fields": {"owner": "hidden"}},
    )
    assert put.status_code == 200, put.text

    for who, shown in ((rep, False), (owner.headers, True)):
        seen = await client.get(f"/v1/activities/{task}/history", headers=who)
        assert seen.status_code == 200, seen.text
        entries = seen.json()
        # The action and when stay; who did it follows Owner, as createdBy/completedBy do.
        assert [e["text"] for e in entries] == ["Marked done (connected)", "Created"]
        assert all(("userName" in e) is shown for e in entries), seen.text
        assert ("Member" in seen.text) is shown, seen.text


@pytest.fixture
async def products_cleared(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """Products are not cleared by the shared clean-up (no tenant cascade)."""
    yield
    async with admin_engine.begin() as conn:
        await conn.execute(text("TRUNCATE crm_products CASCADE"))


@pytest.mark.usefixtures("products_cleared")
async def test_hidden_deal_value_hides_rupee_discounts_and_prices_on_quotes(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, rep, "Asha", "9000033331")
    deal = await _deal(client, rep, lead["id"], "0")
    product = await client.post(
        "/v1/products",
        headers=owner.headers,
        json={"name": "Rack", "unitPrice": "1250.00", "hsn": "9403", "taxPct": "18"},
    )
    assert product.status_code == 201, product.text
    item = await client.post(
        f"/v1/deals/{deal['id']}/items",
        headers=owner.headers,
        json={
            "productId": product.json()["id"],
            "description": "Rack",
            "quantity": "4",
            "gstRate": 18,
            "hsn": "9403",
            "discountPct": "10",
        },
    )
    assert item.status_code == 201, item.text
    quote = await client.post(
        f"/v1/deals/{deal['id']}/quote", headers=owner.headers, json={"sameState": True}
    )
    assert quote.status_code == 201, quote.text
    base = f"/v1/quotes/{quote.json()['id']}"
    price = f"{base}/price?productId={product.json()['id']}&quantity=4"
    agent = await _role_id(client, owner.headers, "agent")

    async def seen(who: H) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        got, doc, priced = [
            await client.get(url, headers=who) for url in (base, f"{base}/document", price)
        ]
        for answer in (got, doc, priced):
            assert answer.status_code == 200, answer.text
        return got.json(), doc.json()["document"], priced.json()

    rupees = {"discount", "quoteDiscount"}
    hide = await client.put(
        f"/v1/field-access/{agent}", headers=owner.headers, json={"fields": {"amount": "hidden"}}
    )
    assert hide.status_code == 200, hide.text
    got, doc, priced = await seen(rep)
    assert not rupees & got.keys() and "total" not in got
    assert got["blendedDiscountPct"] == "10.00"
    [line] = got["items"]
    assert not {"unitPrice", "discount", "discountValue", "listPrice"} & line.keys()
    [printed] = doc["lines"]
    assert not {"unitPrice", "discount", "discountAmount", "gross"} & printed.keys()
    assert "discount" not in doc["totals"] and "quoteDiscount" not in doc
    assert not {"unitPrice", "listPrice", "catalogPrice"} & priced.keys()

    # The Owner sees every figure; with only the discount hidden, prices show and discounts don't.
    got, _, priced = await seen(owner.headers)
    assert got["discount"] == "500.00" and priced["unitPrice"] == "1250.00"
    hide = await client.put(
        f"/v1/field-access/{agent}",
        headers=owner.headers,
        json={"fields": {"amount": "edit", "discount": "hidden"}},
    )
    assert hide.status_code == 200, hide.text
    got, doc, priced = await seen(rep)
    assert not {*rupees, "blendedDiscountPct"} & got.keys()
    [line] = got["items"]
    assert line["unitPrice"] == "1250.00" and not {"discount", "discountValue"} & line.keys()
    assert "discountAmount" not in doc["lines"][0]
    assert priced["unitPrice"] == "1250.00"


async def test_hidden_figures_in_text_read_the_same_everywhere_and_are_never_saved_back(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden"}},
    )
    assert put.status_code == 200, put.text
    need = "Call 98111 77702, budget ₹2,50,000"
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "text-1"},
        json={"name": "Gupta Steels", "phone": "+919811177701", "requirement": need},
    )
    assert lead.status_code == 201, lead.text
    lid = lead.json()["id"]
    deal = await client.post(
        f"/v1/leads/{lid}/deal",
        headers=owner.headers,
        json={"name": "Order ₹99,000 Gupta", "amount": "250000", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    note = await client.post(
        f"/v1/leads/{lid}/notes", headers=owner.headers, json={"body": "Agreed ₹1,20,000"}
    )
    assert note.status_code == 201, note.text
    task = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "task",
            "subject": "Collect PO (₹2,40,000)",
            "description": need,
            "leadId": lid,
            "dueAt": "2026-12-20T04:30:00Z",
        },
    )
    assert task.status_code == 201, task.text

    # One rule per text: each string reads the same on every screen and export of the Admin.
    shown = "Call (phone hidden), budget ₹ (hidden)"
    detail = (await client.get(f"/v1/leads/{lid}/detail", headers=admin)).json()
    assert (await client.get(f"/v1/leads/{lid}", headers=admin)).json()["requirement"] == shown
    assert detail["lead"]["requirement"] == shown
    assert detail["deal"]["name"] == "Order ₹ (hidden) Gupta"
    assert [n["body"] for n in detail["notes"]] == ["Agreed ₹ (hidden)"]
    seen = (await client.get(f"/v1/activities/{task.json()['id']}", headers=admin)).json()
    assert (seen["subject"], seen["description"]) == ("Collect PO (₹ (hidden))", shown)
    for kind in ("leads", "deals", "activities"):
        export = await client.get(f"/v1/crm/exports/{kind}?format=csv", headers=admin)
        assert export.status_code == 200, export.text
        assert "98111" not in export.text and "₹2,50,000" not in export.text, kind
        assert "₹99,000" not in export.text and "₹2,40,000" not in export.text, kind
    # A search finds no figure the Admin cannot see; the Owner's does.
    for who, found in ((admin, 0), (owner.headers, 1)):
        leads = await client.get("/v1/leads", headers=who, params={"q": "2,50,000"})
        tasks = await client.get(
            "/v1/activities", headers=who, params={"q": "2,40,000", "scope": "all"}
        )
        assert (len(leads.json()), len(tasks.json())) == (found, found)
        assert tasks.headers["x-total-count"] == str(found)

    # Sent back as shown (the edit form saves every field), the stored text stays.
    edit = await client.patch(
        f"/v1/activities/{task.json()['id']}",
        headers=admin,
        json={**{k: seen[k] for k in ("subject", "description")}, "dueAt": "2026-12-21T04:30:00Z"},
    )
    assert edit.status_code == 200, edit.text
    renamed = await client.put(
        f"/v1/deals/{deal.json()['id']}",
        headers=admin,
        json={"name": detail["deal"]["name"], "version": deal.json()["version"]},
    )
    assert renamed.status_code == 200, renamed.text
    mine = (await client.get(f"/v1/activities/{task.json()['id']}", headers=owner.headers)).json()
    assert (mine["subject"], mine["description"]) == ("Collect PO (₹2,40,000)", need)
    assert mine["dueAt"].startswith("2026-12-21")
    theirs = (await client.get(f"/v1/deals/{deal.json()['id']}", headers=owner.headers)).json()
    assert theirs["name"] == "Order ₹99,000 Gupta"

    # Changed but still carrying a hidden marker: refused, naming the field, and nothing of that
    # save is kept (not the due date either); the Owner's text stays.
    tid, did = task.json()["id"], deal.json()["id"]
    contact = (await client.get(f"/v1/leads/{lid}", headers=admin)).json()["customerId"]
    await client.patch(
        f"/v1/contacts/{contact}", headers=owner.headers, json={"company": "Iyer 9811177709 Pvt"}
    )
    # An open lead (the first one is now a deal).
    other = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "text-2"},
        json={"name": "Shah Mills", "phone": "+919811177705", "requirement": need},
    )
    assert other.status_code == 201, other.text
    partial = [
        (
            "PATCH",
            f"/v1/activities/{tid}",
            {"subject": seen["subject"] + " - urgent", "dueAt": "2026-12-22T04:30:00Z"},
            "subject",
        ),
        ("PATCH", f"/v1/activities/{tid}", {"description": shown + " after 5pm"}, "description"),
        (
            "PATCH",
            f"/v1/leads/{other.json()['id']}",
            {"requirement": shown + "; needs 20 rolls"},
            "requirement",
        ),
        (
            "PUT",
            f"/v1/deals/{did}",
            {
                "name": detail["deal"]["name"] + " (revised)",
                "stage": "qualified",
                "version": theirs["version"],
            },
            "name",
        ),
        ("PATCH", f"/v1/contacts/{contact}", {"company": "Iyer (phone hidden) Pvt Ltd"}, "company"),
    ]
    for method, url, body, field in partial:
        refused = await client.request(method, url, headers=admin, json=body)
        assert refused.status_code == 422, (url, refused.text)
        error = refused.json()["error"]
        assert error["code"] == "text_has_hidden_values" and error["detail"] == {"field": field}
        assert "contains hidden values" in error["message"]
    mine = (await client.get(f"/v1/activities/{tid}", headers=owner.headers)).json()
    assert (mine["subject"], mine["description"]) == ("Collect PO (₹2,40,000)", need)
    assert mine["dueAt"].startswith("2026-12-21")
    assert (await client.get(f"/v1/leads/{other.json()['id']}", headers=owner.headers)).json()[
        "requirement"
    ] == need
    theirs = (await client.get(f"/v1/deals/{did}", headers=owner.headers)).json()
    assert (theirs["name"], theirs["stage"]) == ("Order ₹99,000 Gupta", "new")
    company = (await client.get(f"/v1/contacts/{contact}", headers=owner.headers)).json()["company"]
    assert company == "Iyer 9811177709 Pvt"
    # Written over in full (no marker), the Admin's own text is saved.
    fresh = await client.patch(
        f"/v1/activities/{tid}", headers=admin, json={"subject": "Fresh subject"}
    )
    assert fresh.status_code == 200 and fresh.json()["subject"] == "Fresh subject", fresh.text

    # Only what is hidden goes: with Email alone hidden, figures and phones read as typed.
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "edit", "amount": "edit", "email": "hidden"}},
    )
    assert put.status_code == 200, put.text
    assert (await client.get(f"/v1/leads/{lid}", headers=admin)).json()["requirement"] == need


async def test_text_sent_back_as_shown_is_the_stored_text_for_all_a_save_does(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    """Decided as the value is taken in, not at flush: no company link, history line, audit
    detail or quote line made in the same save ever reads the markers."""
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden"}},
    )
    assert put.status_code == 200, put.text
    company, need = "Iyer 9123456789 Pvt", "Call 98111 77702, budget ₹2,50,000"
    lead = await _lead(client, owner.headers, "Iyer", "9000033331")
    cid = lead["customerId"]
    made = await client.patch(
        f"/v1/contacts/{cid}", headers=owner.headers, json={"company": company}
    )
    assert made.status_code == 200, made.text
    account = made.json()["accountId"]
    deal = await _deal(client, owner.headers, lead["id"], "99000")
    named = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=owner.headers,
        json={"name": "Order ₹99,000 Iyer", "version": deal["version"]},
    )
    assert named.status_code == 200, named.text
    other = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "as-shown-2"},
        json={
            "name": "Shah 9811177705",
            "phone": "+919811177705",
            "company": "Shah 9811177706 Mills",
            "requirement": need,
        },
    )
    assert other.status_code == 201, other.text

    # The customer: only the name changes; the company sent back as shown keeps its account.
    seen = (await client.get(f"/v1/contacts/{cid}", headers=admin)).json()
    assert seen["company"] == "Iyer (phone hidden) Pvt"
    saved = await client.patch(
        f"/v1/contacts/{cid}", headers=admin, json={"name": "Iyer R", "company": seen["company"]}
    )
    assert saved.status_code == 200, saved.text
    mine = (await client.get(f"/v1/contacts/{cid}", headers=owner.headers)).json()
    assert (mine["name"], mine["company"], mine["accountId"]) == ("Iyer R", company, account)
    # The company keeps its name, as typed; no other company is made.
    renamed = await client.patch(
        f"/v1/accounts/{account}", headers=admin, json={"name": seen["company"]}
    )
    assert renamed.status_code == 200, renamed.text
    companies = (await client.get("/v1/accounts", headers=owner.headers)).json()
    assert sorted(c["name"] for c in companies) == [company, "Shah 9811177706 Mills"]

    # The deal: a stage-only save records no rename.
    theirs = (await client.get(f"/v1/deals/{deal['id']}", headers=admin)).json()
    staged = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=admin,
        json={"name": theirs["name"], "stage": "qualified", "version": theirs["version"]},
    )
    assert staged.status_code == 200, staged.text
    # The lead: name, company and requirement sent back as shown with a new stage.
    shown = (await client.get(f"/v1/leads/{other.json()['id']}", headers=admin)).json()
    moved = await client.patch(
        f"/v1/leads/{other.json()['id']}",
        headers=admin,
        json={
            "name": shown["contactName"],
            **{k: shown[k] for k in ("company", "requirement")},
            "stage": "contacted",
        },
    )
    assert moved.status_code == 200, moved.text
    async with admin_engine.connect() as db:
        details = (
            await db.scalars(
                text(
                    "SELECT details::text FROM audit_log WHERE action IN"
                    " ('deal.updated', 'lead.updated', 'contact.updated', 'account.updated')"
                    " AND user_id = (SELECT id FROM users WHERE email = 'admin@example.com')"
                )
            )
        ).all()
        history = (
            await db.scalars(text("SELECT field FROM crm_deal_history WHERE field = 'name'"))
        ).all()
        hidden = await db.scalar(
            text("SELECT count(*) FROM crm_accounts WHERE name LIKE '%hidden%'")
        )
    assert details and not [d for d in details if "hidden" in d], details
    assert not [d for d in details if "from_name" in d or "from_requirement" in d], details
    assert len(history) == 1 and hidden == 0  # the Owner's own rename only
    mine = (await client.get(f"/v1/leads/{other.json()['id']}", headers=owner.headers)).json()
    assert (mine["contactName"], mine["requirement"], mine["stage"]) == (
        "Shah 9811177705",
        need,
        "contacted",
    )

    # A quote saved whole: its bill-to and its lines (new rows) keep the stored text too.
    allow = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "edit"}},
    )
    assert allow.status_code == 200, allow.text
    item = await client.post(
        f"/v1/deals/{deal['id']}/items",
        headers=owner.headers,
        json={
            "description": "Racks, call 9811177702",
            "unitPrice": "1250",
            "quantity": "1",
            "gstRate": 18,
            "hsn": "9403",
        },
    )
    assert item.status_code == 201, item.text
    quote = await client.post(
        f"/v1/deals/{deal['id']}/quote", headers=owner.headers, json={"sameState": True}
    )
    assert quote.status_code == 201, quote.text
    url = f"/v1/quotes/{quote.json()['id']}"
    q = (await client.get(url, headers=admin)).json()
    [line] = q["items"]
    assert line["description"] == "Racks, call (phone hidden)"
    body = {
        "lockVersion": q["lockVersion"],
        "title": "Racks",
        "billTo": {k: v for k, v in q["billTo"].items() if k != "stateCode" and v is not None},
        "lines": [
            {
                "description": line["description"],
                "quantity": line["quantity"],
                "unitPrice": line["unitPrice"],
                "gstRate": int(float(line["gstRate"])),
                "hsn": line["hsn"],
            }
        ],
    }
    assert (await client.put(url, headers=admin, json=body)).status_code == 200
    q = (await client.get(url, headers=owner.headers)).json()
    assert q["items"][0]["description"] == "Racks, call 9811177702"
    assert q["billTo"]["company"] == company
    body["lockVersion"] = q["lockVersion"]
    body["lines"][0]["description"] += " - urgent"
    refused = await client.put(url, headers=admin, json=body)
    assert refused.status_code == 422, refused.text


async def test_an_unchanged_save_of_a_lost_deal_or_of_sequence_steps_writes_nothing_new(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    """A lost reason and a sequence step's text sent back as shown are the stored text: no new
    version, history, audit or activity on the lead, and no markers saved; changed, refused."""
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden"}},
    )
    assert put.status_code == 200, put.text
    reason = "Competitor quoted ₹2,000/m, call 9811177702"
    lead = await _lead(client, owner.headers, "Iyer", "9000033332")
    deal = await _deal(client, owner.headers, lead["id"], "99000")
    url = f"/v1/deals/{deal['id']}"
    lost = await client.put(
        url,
        headers=owner.headers,
        json={
            "name": deal["name"],
            "stage": "lost",
            "lostCategory": "competitor",
            "lostReason": reason,
            "version": deal["version"],
        },
    )
    assert lost.status_code == 200, lost.text

    async def written() -> tuple[Any, ...]:
        async with admin_engine.connect() as db:
            row = (
                await db.execute(
                    text(
                        "SELECT d.version, d.updated_at, d.lost_reason, l.last_activity_at,"
                        " (SELECT count(*) FROM audit_log), (SELECT count(*) FROM crm_deal_history)"
                        " FROM deals d JOIN leads l ON l.id = d.lead_id WHERE d.id = :id"
                    ),
                    {"id": int(deal["id"])},
                )
            ).one()
        return tuple(row)

    before = await written()
    theirs = (await client.get(url, headers=admin)).json()
    assert theirs["lostReason"] == "Competitor quoted ₹ (hidden)/m, call (phone hidden)"
    form = {
        k: theirs[k] for k in ("name", "stage", "lostCategory", "lostReason", "expectedCloseAt")
    }
    saved = await client.put(url, headers=admin, json={**form, "version": theirs["version"]})
    assert saved.status_code == 200, saved.text
    assert await written() == before
    changed = await client.put(
        url,
        headers=admin,
        json={**form, "lostReason": form["lostReason"] + "!", "version": theirs["version"]},
    )
    assert changed.status_code == 422, changed.text
    assert changed.json()["error"]["code"] == "text_has_hidden_values"
    assert changed.json()["error"]["message"].startswith("Lost reason:")
    assert await written() == before

    # Sequence steps are saved as new rows: text sent back as shown keeps the stored text.
    made = await client.post(
        "/v1/sequences", headers=owner.headers, json={"name": "Chase", "visibility": "company"}
    )
    assert made.status_code == 201, made.text
    steps = f"/v1/sequences/{made.json()['id']}/steps"
    call = {"subject": "Call back", "instructions": "Ring 9811177702, offer ₹1,200/m"}
    first = {"kind": "call", "delayMinutes": 0, "config": call}
    assert (await client.put(steps, headers=owner.headers, json={"steps": [first]})).is_success
    seen = (await client.get(f"/v1/sequences/{made.json()['id']}", headers=admin)).json()
    config = seen["steps"][0]["config"]
    assert config["instructions"] == "Ring (phone hidden), offer ₹ (hidden)/m"
    again = {"kind": "call", "delayMinutes": 60, "config": config}
    resaved = await client.put(steps, headers=admin, json={"steps": [again]})
    assert resaved.status_code == 200, resaved.text
    mine = (await client.get(f"/v1/sequences/{made.json()['id']}", headers=owner.headers)).json()
    assert mine["steps"][0]["config"]["instructions"] == call["instructions"]
    assert mine["steps"][0]["delayMinutes"] == 60
    edited = {**again, "config": {**config, "instructions": "Ring (phone hidden) today"}}
    refused = await client.put(steps, headers=admin, json={"steps": [edited]})
    assert refused.status_code == 422, refused.text


async def test_a_whatsapp_template_sent_back_as_shown_keeps_its_stored_text(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    """A template's parts (JSON) are not text columns, so the column listener never sees them:
    sent back as a manager with Phone and Deal value hidden was shown, they keep the stored text,
    and changed text with a hidden marker is refused."""
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "manager@example.com", "manager")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'manager')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden"}},
    )
    assert put.status_code == 200, put.text
    parts = {
        "header": {"type": "text", "text": "Save ₹500 today"},
        "body": "Hi {{1}}, call 9811177702 for ₹2,000 off.",
        "footer": "Ring 98111 77702",
        "buttons": [
            {"type": "phone_number", "text": "Call us", "url": "", "phone_number": "+919811177702"},
            {"type": "url", "text": "Shop", "url": "https://x.in/p/9811177702", "phone_number": ""},
        ],
    }
    made = await client.post(
        "/v1/templates",
        headers=owner.headers,
        json={
            "name": "offer",
            "channel": "whatsapp",
            "components": parts,
            "tags": ["VIP 9811177702"],
        },
    )
    assert made.status_code == 201, made.text
    url = f"/v1/templates/{made.json()['id']}"

    async def stored() -> tuple[Any, ...]:
        async with admin_engine.connect() as db:
            row = await db.execute(
                text("SELECT components, tags FROM message_templates WHERE id = :id"),
                {"id": int(made.json()["id"])},
            )
            return tuple(row.one())

    theirs = next(
        t
        for t in (await client.get("/v1/templates", headers=manager)).json()
        if t["name"] == "offer"
    )
    shown = theirs["components"]
    assert shown["body"] == "Hi {{1}}, call (phone hidden) for ₹ (hidden) off."
    assert "phone_number" not in shown["buttons"][0]
    assert shown["buttons"][1]["url"] == parts["buttons"][1]["url"]
    # The manager renames a button and saves the rest as shown: the stored text stays.
    shown["buttons"][0]["text"] = "Ring us"
    saved = await client.patch(
        url, headers=manager, json={"components": shown, "tags": theirs["tags"]}
    )
    assert saved.status_code == 200, saved.text
    components, tags = await stored()
    assert components == {
        **parts,
        "buttons": [{**parts["buttons"][0], "text": "Ring us"}, parts["buttons"][1]],
    }
    assert tags == ["VIP 9811177702"]
    # Changed text that still carries a marker would save the marker: refused, nothing written.
    edited = {**shown, "body": shown["body"] + " Hurry!"}
    refused = await client.patch(url, headers=manager, json={"components": edited})
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "text_has_hidden_values"
    assert (await stored())[0] == components


# Typed text and what it reads as with Deal value and Phone hidden (T-crm-sales-116 retest).
READS = [
    ("RS-485 cable 200 m", "RS-485 cable 200 m"),
    ("rs 232 adaptor", "rs 232 adaptor"),
    ("RS485 and RS232 ports", "RS485 and RS232 ports"),
    (
        "RS6000 server, RS 2000 scanner, RS485,2-wire",
        "RS6000 server, RS 2000 scanner, RS485,2-wire",
    ),
    ("rs 12.35 lakh or RS12.35L", "₹ (hidden) or ₹ (hidden)"),
    ("Rs12,35,000, rs 1,200 or RS45000", "₹ (hidden), ₹ (hidden) or ₹ (hidden)"),
    ("HSN 52081190 cotton", "HSN 52081190 cotton"),
    ("Pin 560001, sizes 6 8 10 12 14 16", "Pin 560001, sizes 6 8 10 12 14 16"),
    ("Budget ₹2,50,000 or Rs. 3 lakh", "Budget ₹ (hidden) or ₹ (hidden)"),
    ("INR 45000 and Rs 1,200/m", "₹ (hidden) and ₹ (hidden)/m"),
    ("Mrs 5 visits", "Mrs 5 visits"),
    ("https://zoom.us/j/9123456780?pwd=abc", "https://zoom.us/j/9123456780?pwd=abc"),
    ("www.shop.in/p/₹999 and ₹999", "www.shop.in/p/₹999 and ₹ (hidden)"),
    ("Call 9811177702", "Call (phone hidden)"),
    ("+91 98111 77702, 91-9811177702", "(phone hidden), (phone hidden)"),
    (
        "Phone 098111 77702 / 98-111-77702 / 9811 177 702",
        "Phone (phone hidden) / (phone hidden) / (phone hidden)",
    ),
    ("Ref 98765-43210", "Ref (phone hidden)"),
    # A bare 10-digit number starting 6-9 reads as a phone: text cannot tell it from one.
    ("PO 8012345678 Kanpur", "PO (phone hidden) Kanpur"),
    ("9811177702123", "9811177702123"),
    ("Call 9811177702 9811177703", "Call (phone hidden) (phone hidden)"),
    ("Call 98111 77702 12 rolls", "Call (phone hidden) 12 rolls"),
    ("98111 777021", "98111 777021"),
    ("9811177702", "(phone hidden)"),
    ("98111 77702", "(phone hidden)"),
    ("98111-77702", "(phone hidden)"),
    ("+91 98111 77702", "(phone hidden)"),
    ("+91-98111-77702", "(phone hidden)"),
    ("+919811177702", "(phone hidden)"),
    ("098111 77702", "(phone hidden)"),
    ("9811 177 702", "(phone hidden)"),
    ("98-111-77702", "(phone hidden)"),
    ("981 117 7702", "(phone hidden)"),
    ("98 1117 7702", "(phone hidden)"),
    ("Call 9811177702,9811177703", "Call (phone hidden),(phone hidden)"),
    ("PO 12 98111 77702 rolls 4", "PO 12 (phone hidden) rolls 4"),
    ("UPI 9811177702@ybl", "UPI (phone hidden)@ybl"),
    ("ring 98111 77702.", "ring (phone hidden)."),
    # Split only where people split a phone: lists of sizes and counts read as typed, and so
    # does a phone split elsewhere ("98 11 17 77 02"), which no such list can be told from.
    ("(98111) 77702", "(98111) 77702"),
    ("dia 65 80 100 125 mm", "dia 65 80 100 125 mm"),
    ("sizes 65 70 75 80 85", "sizes 65 70 75 80 85"),
    ("width 44 58 60 72 inch", "width 44 58 60 72 inch"),
    ("GSM 90 100 120 150", "GSM 90 100 120 150"),
    ("rolls 6 8 10 12 14 16", "rolls 6 8 10 12 14 16"),
    ("pipe 75 90 110 125 160 mm", "pipe 75 90 110 125 160 mm"),
    ("qty 600 700 800 900 pcs", "qty 600 700 800 900 pcs"),
    ("dates 7 8 9 10 11 12 Dec", "dates 7 8 9 10 11 12 Dec"),
    ("bearings 6201 6202 6203", "bearings 6201 6202 6203"),
    ("count 60 80 100 120", "count 60 80 100 120"),
    ("lots 7 50 100 1000", "lots 7 50 100 1000"),
    ("Sizes: 8 10 12 14 16 18 20", "Sizes: 8 10 12 14 16 18 20"),
    ("98 11 17 77 02", "98 11 17 77 02"),
    ("Budget ₹2,40,000, call 98111 79126", "Budget ₹ (hidden), call (phone hidden)"),
]


async def test_hidden_figures_in_text_are_found_alike_in_python_and_postgres(
    admin_engine: AsyncEngine,
) -> None:
    from sqlalchemy import literal, select

    from janus_api.crm.field_security import scrub_text, scrubbed_column

    hidden = frozenset({"amount", "phone"})
    for typed, reads in READS:
        assert scrub_text(typed, hidden) == reads, typed
    async with admin_engine.connect() as db:
        for typed, reads in READS:
            in_sql = await db.scalar(select(scrubbed_column(literal(typed), hidden)))
            assert in_sql == reads, typed


async def test_a_new_record_made_from_shown_text_holds_the_real_text_or_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden"}},
    )
    assert put.status_code == 200, put.text
    need = "Budget ₹2,40,000, call 98111 79126"
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "new-1"},
        json={
            "name": "Ravi 98111 79126",
            "phone": "+919811179126",
            "company": "Ravi Mills",
            "requirement": need,
        },
    )
    assert made.status_code == 201, made.text
    lid = made.json()["id"]
    seen = (await client.get(f"/v1/leads/{lid}", headers=admin)).json()
    assert seen["contactName"] == "Ravi (phone hidden)"

    # The deal form's name, left as prefilled from the lead as shown: the deal holds the real name.
    deal = await client.post(
        f"/v1/leads/{lid}/deal",
        headers=admin,
        json={"name": seen["contactName"], "amount": "50000", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    assert deal.json()["name"] == "Ravi (phone hidden)"
    did = deal.json()["id"]
    assert (await client.get(f"/v1/deals/{did}", headers=owner.headers)).json()[
        "name"
    ] == "Ravi 98111 79126"
    # A call logged "with" the customer as shown, and Janus's proposed task for the lead.
    call = await client.post(
        "/v1/activities",
        headers=admin,
        json={
            "kind": "task",
            "subject": f"Call with {seen['contactName']} about {deal.json()['name']}",
            "leadId": lid,
            "dueAt": "2026-12-20T04:30:00Z",
        },
    )
    assert call.status_code == 201, call.text
    card = await client.post(
        f"/v1/crm/ai/records/lead/{lid}/task",
        headers=admin,
        json={
            "kind": "call",
            "title": f"Call {seen['contactName']}",
            "dueAt": "2026-12-21T04:30:00Z",
        },
    )
    assert card.status_code == 200, card.text
    done = await client.post(f"/v1/ai/actions/{card.json()['id']}/approve", headers=admin)
    assert done.json()["status"] == "done", done.text
    for tid, subject in (
        (call.json()["id"], "Call with Ravi 98111 79126 about Ravi 98111 79126"),
        (done.json()["result"]["recordId"], "Call Ravi 98111 79126"),
    ):
        mine = (await client.get(f"/v1/activities/{tid}", headers=owner.headers)).json()
        assert mine["subject"] == subject

    async def counts() -> tuple[int, ...]:
        async with admin_engine.connect() as db:
            row = (
                await db.execute(
                    text(
                        "SELECT (SELECT count(*) FROM crm_activities),"
                        " (SELECT count(*) FROM leads), (SELECT count(*) FROM deals),"
                        " (SELECT count(*) FROM contacts)"
                    )
                )
            ).one()
        return tuple(row)

    # Text with a marker that is no name of the record it is for: refused, naming the field, and
    # nothing is made.
    other = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "new-2"},
        json={"name": "Shah Mills", "phone": "+919811179127"},
    )
    assert other.status_code == 201, other.text
    before = await counts()
    refused = [
        (
            "/v1/activities",
            {
                "kind": "task",
                "subject": f"Follow up: {seen['requirement']}",
                "leadId": lid,
                "dueAt": "2026-12-20T04:30:00Z",
            },
            "subject",
        ),
        (
            "/v1/leads",
            {
                "name": seen["contactName"] + " (2)",
                "phone": "+919811179128",
                "skipDuplicateCheck": True,
            },
            "name",
        ),
        (f"/v1/leads/{lid}/notes", {"body": f"Spoke: {seen['requirement']}"}, "description"),
        (
            f"/v1/leads/{other.json()['id']}/deal",
            {"name": "Order ₹ (hidden)", "amount": "1000", "stage": "new"},
            "name",
        ),
    ]
    for url, body, field in refused:
        answer = await client.post(url, headers={**admin, "Idempotency-Key": url}, json=body)
        assert answer.status_code == 422, (url, answer.text)
        error = answer.json()["error"]
        assert error["code"] == "text_has_hidden_values" and error["detail"] == {"field": field}
        assert "Type it without them" in error["message"]
    unresolved = await client.post(
        f"/v1/crm/ai/records/lead/{lid}/task",
        headers=admin,
        json={
            "kind": "call",
            "title": "Call (phone hidden) again",
            "dueAt": "2026-12-22T04:30:00Z",
        },
    )
    failed = await client.post(f"/v1/ai/actions/{unresolved.json()['id']}/approve", headers=admin)
    assert failed.json()["status"] == "failed", failed.text
    # Named as on the card ("Task"), not by the column it is saved in.
    assert failed.json()["error"].startswith("Task: this text contains hidden values")
    assert await counts() == before

    # Nothing hidden from the Owner: their text saves as typed, markers included.
    typed = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={"kind": "task", "subject": "Ask why it read (phone hidden)", "leadId": lid},
    )
    assert typed.status_code == 201 and typed.json()["subject"] == "Ask why it read (phone hidden)"


async def test_a_record_whose_stored_text_holds_markers_can_be_renamed_and_quoted(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden"}},
    )
    assert put.status_code == 200, put.text
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "stored-1"},
        json={"name": "Ravi Mills", "phone": "+919811179126"},
    )
    assert lead.status_code == 201, lead.text
    # A name saved with marker text in it (by someone who could type it).
    stored = "Ravi (phone hidden)"
    deal = await client.post(
        f"/v1/leads/{lead.json()['id']}/deal",
        headers=owner.headers,
        json={"name": stored, "amount": "50000", "stage": "new"},
    )
    assert deal.status_code == 200 and deal.json()["name"] == stored, deal.text
    did = deal.json()["id"]

    # Moved as the deal page sends it (the name as shown), then renamed: the history keeps the old
    # stored name, which is not what she typed.
    shown = (await client.get(f"/v1/deals/{did}", headers=admin)).json()
    moved = await client.put(
        f"/v1/deals/{did}",
        headers=admin,
        json={"name": shown["name"], "stage": "qualified", "version": shown["version"]},
    )
    assert moved.status_code == 200 and moved.json()["name"] == stored, moved.text
    renamed = await client.put(
        f"/v1/deals/{did}",
        headers=admin,
        json={"name": "Ravi order", "stage": "qualified", "version": moved.json()["version"]},
    )
    assert renamed.status_code == 200 and renamed.json()["name"] == "Ravi order", renamed.text
    async with admin_engine.connect() as db:
        history = (
            await db.execute(
                text("SELECT old_value, new_value FROM crm_deal_history WHERE field = 'name'")
            )
        ).all()
    assert [tuple(h) for h in history] == [(stored, "Ravi order")]

    # A quote made from a deal whose stored name holds the markers takes it as its title.
    back = await client.put(
        f"/v1/deals/{did}",
        headers=owner.headers,
        json={"name": stored, "stage": "qualified", "version": renamed.json()["version"]},
    )
    assert back.status_code == 200, back.text
    item = await client.post(
        f"/v1/deals/{did}/items",
        headers=owner.headers,
        json={"description": "Steel racks", "quantity": "2", "unitPrice": "1000", "gstRate": 18},
    )
    assert item.status_code == 201, item.text
    quote = await client.post(f"/v1/deals/{did}/quote", headers=admin, json={"sameState": True})
    assert quote.status_code == 201, quote.text
    assert quote.json()["title"] == stored

    # What she types still may not carry a marker.
    typed = await client.put(
        f"/v1/deals/{did}",
        headers=admin,
        json={
            "name": "Order for (phone hidden)",
            "stage": "qualified",
            "version": (await client.get(f"/v1/deals/{did}", headers=admin)).json()["version"],
        },
    )
    assert typed.status_code == 422, typed.text
    assert typed.json()["error"]["code"] == "text_has_hidden_values"


async def test_janus_proposal_cards_read_with_the_askers_field_access(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden"}},
    )
    assert put.status_code == 200, put.text
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "card-1"},
        json={"name": "Ravi 98111 79126", "phone": "+919811179126"},
    )
    assert made.status_code == 201, made.text
    lid = made.json()["id"]
    phone = "98111 79126"

    def shows_phone(card: dict[str, Any]) -> bool:
        return phone in json.dumps(card, ensure_ascii=False)

    async def propose(title: str) -> str:
        card = await client.post(
            f"/v1/crm/ai/records/lead/{lid}/task",
            headers=admin,
            json={"kind": "call", "title": title, "dueAt": "2026-12-21T04:30:00Z"},
        )
        assert card.status_code == 200, card.text
        assert not shows_phone(card.json())
        return str(card.json()["id"])

    first = await propose("Call Ravi (phone hidden)")
    listed = await client.get("/v1/ai/actions", headers=admin)
    assert listed.status_code == 200, listed.text
    assert listed.json() and not any(shows_phone(c) for c in listed.json()), listed.text
    picked = await client.get("/v1/ai/actions", headers=admin, params={"ids": first})
    assert [c["id"] for c in picked.json()] == [first]
    assert "Ravi (phone hidden)" in picked.json()[0]["summary"]
    assert not shows_phone(picked.json()[0])

    done = await client.post(f"/v1/ai/actions/{first}/approve", headers=admin)
    assert done.json()["status"] == "done", done.text
    assert not shows_phone(done.json())
    # Approved with changes made on the card as shown: the task holds the real name.
    second = await propose("Call Ravi (phone hidden)")
    edited = await client.post(
        f"/v1/ai/actions/{second}/approve",
        headers=admin,
        json={"payload": {"title": "Call Ravi (phone hidden) re cotton"}},
    )
    assert edited.json()["status"] == "done", edited.text
    assert not shows_phone(edited.json())
    for card, subject in (
        (done.json(), "Call Ravi 98111 79126"),
        (edited.json(), "Call Ravi 98111 79126 re cotton"),
    ):
        task = await client.get(
            f"/v1/activities/{card['result']['recordId']}", headers=owner.headers
        )
        assert task.json()["subject"] == subject
    # Nothing hidden from the Owner: their cards read as written.
    mine = await client.post(
        f"/v1/crm/ai/records/lead/{lid}/task",
        headers=owner.headers,
        json={"kind": "call", "title": "Call Ravi", "dueAt": "2026-12-21T04:30:00Z"},
    )
    assert shows_phone((await client.get("/v1/ai/actions", headers=owner.headers)).json()[0])
    assert mine.status_code == 200, mine.text


async def test_saved_janus_chats_read_with_the_readers_field_access(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    role = await _role_id(client, owner.headers, "admin")
    ids = []
    for n in ("42", "43"):
        made = await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": f"ravi-{n}"},
            json={"name": f"Ravi 98111 791{n}", "phone": f"+91981117914{n[1]}"},
        )
        assert made.status_code == 201, made.text
        ids.append(made.json()["id"])
    phone = "98111 7914"

    async def ask(who: H, question: str) -> dict[str, Any]:
        asked = await client.post(
            "/v1/crm/analytics/assistant", headers=who, json={"question": question}
        )
        assert asked.status_code == 200, asked.text
        return dict(asked.json())

    async def saved(who: H, workspace: str = "crm-sales") -> list[dict[str, Any]]:
        chat = await client.get(f"/v1/ai/chats/{workspace}", headers=who)
        assert chat.status_code == 200, chat.text
        return list(chat.json())

    # Asked while every field shows: the chat keeps the answer, choices and cards as written.
    asked = await ask(admin, "Create a task to call Ravi tomorrow at 11")
    assert asked["needs"] and phone in asked["answer"]
    choice = next(c for c in asked["needs"]["choices"] if f"lead #{ids[0]}" in c["value"])
    card = await ask(admin, choice["value"])
    assert card["proposals"] and phone in json.dumps(card["proposals"])

    def report(kind: str, money: str) -> dict[str, Any]:
        return {
            "kind": kind,
            "title": kind,
            "period": None,
            "columns": [
                {"key": "name", "label": "Name", "type": "text"},
                {"key": "n", "label": "Count", "type": "number"},
                {"key": money, "label": money, "type": "money"},
            ],
            "rows": [{"name": "Ravi 98111 79142", "n": 2, money: 370000}],
            "totals": {"name": "Total", "n": 2, money: 370000},
            "chart": {"type": "bar", "x": "name", "y": money},
            "asOf": "2026-12-10T10:00:00Z",
        }

    # Janus rules' answers, kept by the page with their rows.
    business_turns = [
        ("Who is Ravi?", "Ravi 98111 79142 owes ₹45,000", {"rows": []}),
        (
            "Top customers",
            "Your top customer by sales before GST: Ravi 98111 79142 with ₹3.7L.",
            {"rows": [], "report": report("top_customers", "sales")},
        ),
        (
            "Pipeline",
            "Open deals: 3 worth ₹18.2L; customers owe ₹45,000. ₹2L won this month.",
            {"rows": [], "report": report("stages", "value")},
        ),
        # A model's answer, its deal values as plain figures; what it says was hidden is ignored.
        (
            "Sales by stage",
            "| New | 27 | 1,602,799.5 |\n\nNegotiation holds ₹1.5L.",
            {
                "model": "gpt-4o-mini (openai)",
                "report": report("stages", "value"),
                "hiddenWhenAnswered": ["amount", "phone"],
            },
        ),
    ]
    for question, answer, meta in business_turns:
        kept = await client.post(
            "/v1/ai/chats/business",
            headers=admin,
            json={"question": question, "answer": answer, "meta": meta},
        )
        assert kept.status_code == 204, kept.text

    # Hidden later: what was saved before reads as the reader may see it now, in every chat.
    put = await client.put(
        f"/v1/field-access/{role}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden"}},
    )
    assert put.status_code == 200, put.text
    chat = await saved(admin)
    assert len(chat) == 2 and phone not in json.dumps(chat, ensure_ascii=False), chat
    which = chat[0]["meta"]["needs"]
    assert "Ravi (phone hidden)" in chat[0]["answer"]
    assert all("(phone hidden)" in c["label"] for c in which["choices"])
    assert chat[1]["meta"]["proposals"][0]["id"] == card["proposals"][0]["id"]
    # A Business chat reads as its live answer would: Deal value hides deals' rupees and report
    # columns only, never the books' figures (sales, what customers owe).
    business = await saved(admin, "business")
    assert phone not in json.dumps(business, ensure_ascii=False)
    assert business[0]["answer"] == "Ravi (phone hidden) owes ₹45,000"
    top = business[1]["meta"]["report"]
    assert "₹3.7L" in business[1]["answer"] and top["rows"][0]["sales"] == 370000
    assert top["rows"][0]["name"] == "Ravi (phone hidden)" and top["chart"]["y"] == "sales"
    assert business[2]["answer"] == (
        "Open deals: 3 worth ₹ (hidden); customers owe ₹45,000. ₹ (hidden) won this month."
    )
    stages = business[2]["meta"]["report"]
    assert [c["key"] for c in stages["columns"]] == ["name", "n"]
    assert "value" not in stages["rows"][0] and "value" not in stages["totals"]
    assert stages["chart"]["y"] == "n"
    # The model was given deal values then: its words are not shown, Janus's report is.
    assert business[3]["answer"] == ASK_AGAIN
    assert business[3]["meta"]["report"] == stages
    assert "hiddenWhenAnswered" not in json.dumps(business + chat)
    # A model's answer given under the same access reads as given (a phone hidden still is).
    given = "Sales ₹3.7L from 2 won deals. Call Ravi 98111 79142."
    kept = await client.post(
        "/v1/ai/chats/business",
        headers=admin,
        json={"question": "Sales?", "answer": given, "meta": {"model": "gpt-4o-mini (openai)"}},
    )
    assert kept.status_code == 204, kept.text
    later = (await saved(admin, "business"))[4]
    assert later["answer"] == "Sales ₹3.7L from 2 won deals. Call Ravi (phone hidden)."
    # A choice from the saved chat still picks its record.
    again = next(c for c in which["choices"] if f"lead #{ids[0]}" in c["value"])
    picked = await ask(admin, again["value"])
    assert [p["kind"] for p in picked["proposals"]] == ["create_task"], picked
    assert f"lead #{ids[0]}" in json.dumps(picked["proposals"][0])

    # Nothing is hidden from the Owner: their own chat reads as written.
    await ask(owner.headers, "Create a task to call Ravi tomorrow at 11")
    assert phone in json.dumps(await saved(owner.headers), ensure_ascii=False)


def test_a_crm_model_answer_given_before_a_field_was_hidden_reads_as_ask_again() -> None:
    from janus_api.crm.field_security import chat_as_read

    report = {
        "columns": [{"key": "name", "type": "text"}, {"key": "won", "type": "money"}],
        "rows": [{"name": "Acme", "won": 45000}],
    }
    items = [{"label": "Acme", "detail": "2 deals", "href": "/deals/7"}]

    def turn(mode: str, then: list[str] | None) -> dict[str, Any]:
        meta = {"mode": mode, "report": report, "items": items, "hiddenWhenAnswered": then}
        return {"id": "1", "question": "Pipeline?", "answer": "Acme 1,602,799.5", "meta": meta}

    hidden = frozenset({"amount"})
    old, before, same, rules = chat_as_read(
        [turn("ai", None), turn("ai", []), turn("ai", ["amount"]), turn("rules", [])], hidden
    )
    assert old["answer"] == before["answer"] == ASK_AGAIN
    # A turn not marked as Janus rules may be a model's words.
    unmarked = {"id": "2", "question": "Pipeline?", "answer": "Acme 1,602,799.5", "meta": {}}
    assert chat_as_read([unmarked], hidden)[0]["answer"] == ASK_AGAIN
    assert before["meta"]["items"] == items and before["meta"]["report"]["columns"] == [
        {"key": "name", "type": "text"}
    ]
    assert same["answer"] == rules["answer"] == "Acme 1,602,799.5"
    assert all("hiddenWhenAnswered" not in t["meta"] for t in (old, before, same, rules))
    # Nothing hidden from the reader (the Owner): every answer reads as written.
    assert chat_as_read([turn("ai", None)], frozenset())[0]["answer"] == "Acme 1,602,799.5"


def test_a_saved_chat_report_loses_its_hidden_columns_and_the_saved_copy_stays() -> None:
    from janus_api.crm.field_security import chat_turn

    report = {
        "columns": [{"key": "name", "type": "text"}, {"key": "won", "type": "money"}],
        "rows": [{"name": "Ravi 98111 79142", "won": 45000}],
        "totals": {"won": 45000},
        "chart": {"y": "won"},
    }
    turn = {"id": "1", "question": "Won by customer", "answer": "", "meta": {"report": report}}
    shown = chat_turn(turn, frozenset({"amount", "phone"}))["meta"]["report"]
    assert shown["columns"] == [{"key": "name", "type": "text"}]
    assert shown["rows"] == [{"name": "Ravi (phone hidden)"}] and shown["chart"] is None
    assert turn["meta"]["report"]["rows"][0]["won"] == 45000


async def test_with_phone_hidden_a_list_of_sizes_reads_as_typed_is_found_and_can_be_edited(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    put = await client.put(
        f"/v1/field-access/{await _role_id(client, owner.headers, 'admin')}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden"}},
    )
    assert put.status_code == 200, put.text
    subject = "Quote HDPE pipe dia 65 80 100 125 mm"
    description = "Sizes 65 70 75 80 85 mm, count 60 80 100 120; call 98111 79126"
    task = await client.post(
        "/v1/activities",
        headers=admin,
        json={"kind": "task", "subject": subject, "description": description},
    )
    assert task.status_code == 201, task.text
    seen = (await client.get(f"/v1/activities/{task.json()['id']}", headers=admin)).json()
    assert seen["subject"] == subject
    assert (
        seen["description"] == "Sizes 65 70 75 80 85 mm, count 60 80 100 120; call (phone hidden)"
    )
    found = await client.get("/v1/activities", headers=admin, params={"q": "100 125"})
    assert [a["id"] for a in found.json()] == [task.json()["id"]]
    edit = await client.patch(
        f"/v1/activities/{task.json()['id']}",
        headers=admin,
        json={"subject": subject + " - urgent"},
    )
    assert edit.status_code == 200 and edit.json()["subject"] == subject + " - urgent", edit.text
