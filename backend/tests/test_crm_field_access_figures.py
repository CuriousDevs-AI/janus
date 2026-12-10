"""Field-level security beyond the record screens: a role with Deal value hidden gets no money from
Sales Analytics, the forecast's totals, the morning emails or a sort by value; a role whose Owner
field is read only cannot claim a lead. The Owner is unaffected."""

import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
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

from janus_api.core.db import session_factory
from janus_api.core.tenancy import set_context
from janus_api.crm.service import capture, manual_connection
from janus_api.sources.models import IngestReceipt
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

H = dict[str, str]
MONEY = ("45000", "45,000", "9000", "9,000", "54000", "54,000")


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _lead(client: httpx.AsyncClient, who: H, name: str, phone: str) -> dict[str, Any]:
    made = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": f"{name}-{phone}"},
        json={"name": name, "phone": phone},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def _deal(
    client: httpx.AsyncClient, who: H, lead: str, amount: str, close: date | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"name": f"Order for {lead}", "amount": amount, "stage": "new"}
    if close is not None:
        body["expectedCloseAt"] = close.isoformat()
    made = await client.post(f"/v1/leads/{lead}/deal", headers=who, json=body)
    assert made.status_code == 200, made.text
    return dict(made.json())


async def _set(
    client: httpx.AsyncClient, owner: Account, role: str, fields: dict[str, str]
) -> None:
    listed = (await client.get("/v1/field-access", headers=owner.headers)).json()
    role_id = next(r["id"] for r in listed["roles"] if r["name"] == role)
    saved = await client.put(
        f"/v1/field-access/{role_id}", headers=owner.headers, json={"fields": fields}
    )
    assert saved.status_code == 200, saved.text


def _no_money(body: str) -> None:
    for figure in MONEY:
        assert figure not in body, f"{figure} leaked: {body[:400]}"


async def test_hidden_deal_value_leaves_no_money_in_analytics_forecast_or_sorting(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    first = await _lead(client, rep, "Asha", "9876543210")
    second = await _lead(client, rep, "Bina", "9876501234")
    today = date.today()
    big = await _deal(client, rep, first["id"], "45000.00", today)
    small = await _deal(client, rep, second["id"], "9000.00", today - timedelta(days=40))

    # Before any rule the rep sees value, and "Deal value" sorts biggest first.
    by_value = (await client.get("/v1/deals?sort=amount", headers=rep)).json()
    assert [d["id"] for d in by_value] == [big["id"], small["id"]]
    shown = (await client.get("/v1/crm/analytics/summary", headers=rep)).json()
    assert shown["now"]["openValue"] == "54000.00"

    await _set(client, owner, "agent", {"amount": "hidden"})

    # Analytics: money keys are gone, counts stay.
    summary = await client.get("/v1/crm/analytics/summary", headers=rep)
    assert summary.status_code == 200, summary.text
    now = summary.json()["now"]
    assert now["openDeals"] == 2
    assert "openValue" not in now and "weightedValue" not in now
    assert "wonValue" not in summary.json()["current"]
    assert "avgDeal" not in summary.json()["current"]
    _no_money(summary.text)
    for path in (
        "pipeline",
        "sources",
        "reps",
        "losses",
        "target",
        "highlights",
        "drill?metric=open_pipeline",
    ):
        got = await client.get(f"/v1/crm/analytics/{path}", headers=rep)
        assert got.status_code == 200, f"{path}: {got.text}"
        _no_money(got.text)
    stages = (await client.get("/v1/crm/analytics/pipeline", headers=rep)).json()["stages"]
    assert stages and all("value" not in s and "weighted" not in s for s in stages)
    assert sum(s["deals"] for s in stages) == 2
    target = (await client.get("/v1/crm/analytics/target", headers=rep)).json()
    assert "won" not in target and "closingValue" not in target and "closingDeals" in target
    reps = (await client.get("/v1/crm/analytics/reps", headers=rep)).json()["rows"]
    assert reps and all("wonValue" not in r and "openValue" not in r for r in reps)
    trend = (await client.get("/v1/crm/analytics/trend?metric=won_value", headers=rep)).json()
    assert trend["hidden"] is True and trend["points"] == []
    counts = (await client.get("/v1/crm/analytics/trend?metric=leads", headers=rep)).json()
    assert counts["hidden"] is False and counts["points"]

    # Forecast: per-deal amounts and every total are gone; counts stay.
    period = today.strftime("%Y-%m")
    forecast = await client.get(f"/v1/forecast?period={period}", headers=rep)
    assert forecast.status_code == 200, forecast.text
    out = forecast.json()
    for key in ("targetAmount", "weightedPipeline", "wonToDate", "gap", "commit", "bestCase"):
        assert key not in out, key
    assert out["slipped"]["count"] == 1 and "value" not in out["slipped"]
    assert all("value" not in s and "weightedValue" not in s for s in out["stageBreakdown"])
    _no_money(forecast.text)
    attainment = await client.get(f"/v1/forecast/reps?period={period}", headers=rep)
    assert attainment.status_code == 200, attainment.text
    _no_money(attainment.text)

    # A sort by value falls back to the usual order (recently changed first).
    usual = [d["id"] for d in (await client.get("/v1/deals", headers=rep)).json()]
    assert usual == [small["id"], big["id"]]
    hidden_sort = [d["id"] for d in (await client.get("/v1/deals?sort=amount", headers=rep)).json()]
    assert hidden_sort == usual
    # Asking Janus for "my biggest open deal" does not pick one by its hidden value.
    asked = await client.post(
        "/v1/crm/analytics/assistant",
        headers=rep,
        json={"question": "Move my biggest open deal to Negotiation"},
    )
    assert asked.status_code == 200, asked.text
    assert "Deal value is hidden for your role" in asked.json()["answer"]
    assert not asked.json()["proposals"]

    # The Owner sees every figure and the real order.
    full = (await client.get("/v1/crm/analytics/summary", headers=owner.headers)).json()
    assert full["now"]["openValue"] == "54000.00"
    owners = (await client.get(f"/v1/forecast?period={period}", headers=owner.headers)).json()
    assert "weightedPipeline" in owners and owners["slipped"]["value"] == "9000.00"
    ranked = (await client.get("/v1/deals?sort=amount", headers=owner.headers)).json()
    assert [d["id"] for d in ranked] == [big["id"], small["id"]]
    money_trend = await client.get(
        "/v1/crm/analytics/trend?metric=won_value", headers=owner.headers
    )
    assert money_trend.json()["hidden"] is False
    owner_asked = await client.post(
        "/v1/crm/analytics/assistant",
        headers=owner.headers,
        json={"question": "Move my biggest open deal to Negotiation"},
    )
    assert "Deal value is hidden" not in owner_asked.json()["answer"]


async def _pool_lead(tenant_id: int, phone: str) -> int:
    """A lead from a source with nobody behind it: in the unassigned pool."""
    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        connection = await manual_connection(db, tenant_id)
        receipt = IngestReceipt(
            tenant_id=tenant_id,
            connection_id=connection.id,
            idempotency_key=f"test-{phone}",
            payload_hash=phone,
            received_day=date.today(),
        )
        db.add(receipt)
        await db.flush()
        _contact, lead_id, _ = await capture(
            db, tenant_id, receipt.id, {"name": f"Caller {phone}", "phone": phone}, None, "webhook"
        )
    return int(lead_id)


async def test_claiming_a_lead_is_refused_when_owner_is_read_only(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead_id = await _pool_lead(owner.tenant_id, "9000000801")
    await _set(client, owner, "agent", {"owner": "read"})

    refused = await client.post(f"/v1/leads/{lead_id}/claim", headers=rep)
    assert refused.status_code == 403, refused.text
    error = refused.json()["error"]
    assert error["code"] == "field_read_only" and "can't take leads" in error["message"]
    # Still in the pool; the Owner can take it.
    taken = await client.post(f"/v1/leads/{lead_id}/claim", headers=owner.headers)
    assert taken.status_code == 200, taken.text

    # Hidden is locked too; back to Edit, claiming works again.
    other = await _pool_lead(owner.tenant_id, "9000000802")
    await _set(client, owner, "agent", {"owner": "hidden"})
    assert (await client.post(f"/v1/leads/{other}/claim", headers=rep)).status_code == 403
    await _set(client, owner, "agent", {"owner": "edit"})
    assert (await client.post(f"/v1/leads/{other}/claim", headers=rep)).status_code == 200


async def test_morning_emails_leave_out_what_the_role_hides(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    from janus_api.business.report_mail import run_once as report_once
    from janus_api.crm.morning import send

    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    await accept_new(client, await invite(client, mailbox, owner, "manager@example.com", "manager"))
    lead = await _lead(client, rep, "Ravi Textiles", "9000000901")
    # Past its close date: "going quiet" on the morning list, with its value.
    await _deal(client, rep, lead["id"], "45000.00", date.today() - timedelta(days=3))
    task = await client.post(
        "/v1/activities",
        headers=rep,
        json={
            "kind": "call",
            "subject": "Call 98765 43210 about the ₹45,000 order",
            "leadId": lead["id"],
            "contactId": lead["customerId"],
            "dueAt": (datetime.now(UTC) - timedelta(hours=2)).isoformat(),
        },
    )
    assert task.status_code == 201, task.text
    await _set(client, owner, "agent", {"amount": "hidden", "phone": "hidden"})
    await _set(client, owner, "manager", {"amount": "hidden"})
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    ids = {m["email"]: int(m["user_id"]) for m in members}

    # The 9:30 task summary, for the rep: the subject loses the figure and the phone.
    claim = SimpleNamespace(
        tenant_id=owner.tenant_id, user_id=ids["rep@example.com"], email="r@example.com", name="Rep"
    )
    async with worker() as db, db.begin():
        await send(db, claim)
    to, _subject, body = mailbox.messages[-1]
    assert to == "r@example.com"
    assert "₹ (hidden)" in body and "(phone hidden)" in body
    assert "45,000" not in body and "98765" not in body

    # The Sales Morning Agent's list for the rep, and the Sales summary for the manager.
    for report, recipients in (
        ("sales-agent", [ids["rep@example.com"]]),
        ("sales-summary", [ids["manager@example.com"], owner.user_id]),
    ):
        made = await client.post(
            "/v1/business/reports/schedules",
            headers=owner.headers,
            json={"report": report, "frequency": "daily", "recipients": recipients},
        )
        assert made.status_code == 201, made.text
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE business_report_schedules SET next_due_at = now() - interval '1 minute'")
        )
    sent_before = len(mailbox.messages)
    while await report_once(worker):
        pass
    mails = {to: body for to, _s, body in mailbox.messages[sent_before:]}
    rep_list = mails["rep@example.com"]
    assert "Ravi Textiles" in rep_list and "45,000" not in rep_list and "98765" not in rep_list
    managers = mails["manager@example.com"]
    assert "Won value: Hidden for your role" in managers
    # The Owner, on the same schedule, gets the figure.
    assert "Won value: ₹" in mails[owner.email]


async def test_workflow_record_picker_follows_field_access(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "adm@example.com", "admin")
    )
    lead = await _lead(client, owner.headers, "Picker Buyer", "9000001101")
    made = await client.post(
        f"/v1/leads/{lead['id']}/deal",
        headers=owner.headers,
        json={"name": "Silk order ₹9,000 advance", "amount": "45000", "stage": "new"},
    )
    assert made.status_code == 200, made.text
    deal = made.json()["id"]
    item = {"description": "Silk", "quantity": "1", "unitPrice": "45000.00", "gstRate": 0}
    added = await client.post(f"/v1/deals/{deal}/items", headers=owner.headers, json=item)
    assert added.status_code == 201, added.text
    quoted = await client.post(
        f"/v1/deals/{deal}/quote", headers=owner.headers, json={"sameState": True}
    )
    assert quoted.status_code == 201, quoted.text

    async def picker(who: H, kind: str, q: str = "") -> list[dict[str, str]]:
        got = await client.get(f"/v1/business/automation-records?type={kind}&q={q}", headers=who)
        assert got.status_code == 200, got.text
        return list(got.json())

    # Nothing hidden: amounts show and a phone finds its lead, as before.
    assert "₹45,000" in (await picker(admin, "deal"))[0]["detail"]
    assert "₹" in (await picker(admin, "quote"))[0]["detail"]
    assert [r["label"] for r in await picker(admin, "lead", "9000001101")] == ["Picker Buyer"]

    await _set(client, owner, "admin", {"amount": "hidden", "phone": "hidden"})

    deals, quotes = await picker(admin, "deal"), await picker(admin, "quote")
    assert deals[0]["label"] == "Silk order ₹ (hidden) advance"
    assert deals[0]["detail"] == "new · Picker Buyer"
    assert quotes[0]["detail"] in ("Draft", "Sent", "Accepted")
    assert "₹ (hidden)" in quotes[0]["label"]
    _no_money(str(deals + quotes))
    # Neither a hidden phone nor a hidden figure in a name finds a record; the name still does.
    assert await picker(admin, "lead", "9000001101") == []
    assert await picker(admin, "deal", "9,000") == []
    assert len(await picker(admin, "lead", "Picker")) == 1
    assert len(await picker(admin, "deal", "Silk")) == 1

    # The Owner sees everything as before.
    assert "₹45,000" in (await picker(owner.headers, "deal"))[0]["detail"]
    assert len(await picker(owner.headers, "lead", "9000001101")) == 1
    assert len(await picker(owner.headers, "deal", "9,000")) == 1


async def test_searches_do_not_match_a_hidden_email_phone_or_gstin(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "adm@example.com", "admin")
    )
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "kavya"},
        json={
            "name": "Kavya Rao",
            "phone": "9876540101",
            "email": "kr.audit@example.com",
            "company": "Acme Traders",
        },
    )
    assert made.status_code == 201, made.text
    account = (await client.get("/v1/accounts", headers=owner.headers)).json()[0]["id"]
    # The product suite's placeholder GSTIN (tests/test_crm_phase2_customers.py).
    saved = await client.patch(
        f"/v1/accounts/{account}", headers=owner.headers, json={"gstin": "27ABCDE1234F1Z0"}
    )
    assert saved.status_code == 200, saved.text
    seq = await client.post(
        "/v1/sequences",
        headers=owner.headers,
        json={
            "name": "Follow up",
            "visibility": "company",
            "settings": {
                "windowStart": "00:00",
                "windowEnd": "23:59",
                "days": [0, 1, 2, 3, 4, 5, 6],
            },
        },
    )
    assert seq.status_code == 201, seq.text
    sid = seq.json()["id"]
    call = {"kind": "call", "config": {"subject": "Call {{contact.first_name}}"}}
    for step in (
        client.put(f"/v1/sequences/{sid}/steps", headers=owner.headers, json={"steps": [call]}),
        client.post(f"/v1/sequences/{sid}/activate", headers=owner.headers),
        client.post(
            f"/v1/sequences/{sid}/enrollments",
            headers=owner.headers,
            json={"leadIds": [made.json()["id"]]},
        ),
    ):
        done = await step
        assert done.status_code == 200, done.text

    async def enrolled(who: H, q: str) -> int:
        got = await client.get(f"/v1/sequences/{sid}/enrollments?q={q}", headers=who)
        assert got.status_code == 200, got.text
        page = got.json()
        assert page["total"] == len(page["items"])
        return int(page["total"])

    async def companies(who: H, q: str) -> list[str]:
        got = await client.get(f"/v1/accounts?q={q}", headers=who)
        assert got.status_code == 200, got.text
        return [a["name"] for a in got.json()]

    # Nothing hidden: email, phone and GSTIN find them, as before.
    assert [await enrolled(admin, q) for q in ("kr.audit@exa", "9876540101")] == [1, 1]
    assert await companies(admin, "27ABCDE") == ["Acme Traders"]

    await _set(client, owner, "admin", {"email": "hidden", "phone": "hidden", "gstin": "hidden"})

    assert [await enrolled(admin, q) for q in ("kr.audit@exa", "9876540101", "Kavya")] == [0, 0, 1]
    assert await companies(admin, "27ABCDE") == []
    assert await companies(admin, "Acme") == ["Acme Traders"]
    # The Owner still finds them by each.
    assert [await enrolled(owner.headers, q) for q in ("kr.audit@exa", "9876540101")] == [1, 1]
    assert await companies(owner.headers, "27ABCDE") == ["Acme Traders"]
