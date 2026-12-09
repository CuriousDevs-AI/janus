import hashlib
import hmac
import json
from datetime import date
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.billing import change
from janus_api.billing import service as billing
from janus_api.core.config import get_settings
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def test_the_plan_is_the_owners_and_covers_every_company(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    second = await client.post(
        "/v1/portfolio/companies", headers=owner.headers, json={"name": "Pune Retail"}
    )
    assert second.status_code == 201, second.text

    start = (await client.get("/v1/billing", headers=owner.headers)).json()
    assert start["owner"] is True and start["plan"] == "free" and start["startedOn"] is None
    assert [plan["id"] for plan in start["plans"]] == ["free", "startup", "growth", "enterprise"]
    assert start["usage"]["companies"] == 2 and start["usage"]["logins"] == 2
    by_company = start["usage"]["byCompany"]
    assert [(row["people"], row["invited"]) for row in by_company] == [(1, 0), (1, 0)]
    assert by_company[1]["name"] == "Pune Retail"
    assert start["invoices"] == [] and start["canChange"] is True

    # Sample invoices need a paid plan; Enterprise is set up with the team, not here.
    refused = await client.post("/v1/billing/sample-invoices", headers=owner.headers, json={})
    assert refused.status_code == 409
    enterprise = await client.put(
        "/v1/billing/plan", headers=owner.headers, json={"plan": "enterprise"}
    )
    assert enterprise.status_code == 409 and enterprise.json()["error"]["code"] == "contact_sales"

    moved = await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "startup"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["plan"] == "startup" and moved.json()["renewsOn"] is not None

    billed = await client.post(
        "/v1/billing/sample-invoices", headers=owner.headers, json={"months": 3}
    )
    assert billed.status_code == 200, billed.text
    # The move itself recorded a month from today, paid, as a sample; this calendar month overlaps
    # it, so only the two months before are added, never billing the same days twice.
    invoices = billed.json()["invoices"]
    assert len(invoices) == 3 and all(item["sample"] for item in invoices)
    assert (
        invoices[0]["status"] == "paid" and invoices[0]["periodStart"] == moved.json()["startedOn"]
    )
    monthly = invoices[1:]
    assert {item["status"] for item in monthly} == {"paid"}
    assert all(item["periodEnd"] < invoices[0]["periodStart"] for item in monthly)
    assert monthly[0]["amount"] == "1999.00" and monthly[0]["gst"] == "359.82"
    assert monthly[0]["total"] == "2358.82"
    # A month already invoiced is not invoiced twice.
    again = await client.post(
        "/v1/billing/sample-invoices", headers=owner.headers, json={"months": 3}
    )
    assert len(again.json()["invoices"]) == 3

    # Someone who owns no company sees that the plan is the Owner's, and cannot change it.
    member = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    await invite(client, mailbox, owner, "waiting@example.com")
    usage = (await client.get("/v1/billing", headers=owner.headers)).json()["usage"]
    first = usage["byCompany"][0]
    assert (first["people"], first["invited"]) == (2, 1) and usage["logins"] == 4
    theirs = (await client.get("/v1/billing", headers=member)).json()
    assert theirs["owner"] is False and theirs["invoices"] == [] and theirs["canChange"] is False
    assert (
        await client.put("/v1/billing/plan", headers=member, json={"plan": "growth"})
    ).status_code == 403
    downgraded = await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "free"})
    assert downgraded.json()["plan"] == "free" and downgraded.json()["renewsOn"] is None


async def test_production_cannot_change_the_plan_or_make_sample_invoices(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    monkeypatch.setattr(get_settings(), "environment", "production")
    view = (await client.get("/v1/billing", headers=owner.headers)).json()
    assert view["canChange"] is False
    changed = await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "startup"})
    assert (
        changed.status_code == 409 and changed.json()["error"]["code"] == "payments_not_connected"
    )
    sample = await client.post("/v1/billing/sample-invoices", headers=owner.headers, json={})
    assert sample.status_code == 404


async def test_the_plan_limits_companies_and_people(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "plan_limits", True)
    owner = await signup(client, mailbox)
    # Free: one company, three people. The Owner is the first person.
    second = await client.post(
        "/v1/portfolio/companies", headers=owner.headers, json={"name": "Pune Retail"}
    )
    assert second.status_code == 409 and second.json()["error"]["code"] == "plan_limit"
    assert second.json()["error"]["message"].startswith(
        "The Free plan includes 1 company, and it is in use. Upgrade to Startup"
    )

    # An admin is limited by the Owner's plan too, though they may not read it.
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    third = await client.post(
        "/v1/invitations", headers=admin, json={"email": "third@example.com", "role": "agent"}
    )
    assert third.status_code in (200, 201), third.text
    full = await client.post(
        "/v1/invitations", headers=admin, json={"email": "fourth@example.com", "role": "agent"}
    )
    assert full.status_code == 409 and full.json()["error"]["code"] == "plan_limit"
    assert full.json()["error"]["message"].startswith(
        "The Free plan includes 3 people, and all are in use."
    )

    upgraded = await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "startup"})
    assert upgraded.status_code == 200
    assert (
        await client.post(
            "/v1/invitations", headers=admin, json={"email": "fourth@example.com", "role": "agent"}
        )
    ).status_code in (200, 201)
    assert (
        await client.post(
            "/v1/portfolio/companies", headers=owner.headers, json={"name": "Pune Retail"}
        )
    ).status_code == 201


async def test_the_plan_includes_workspaces_and_portfolio_features(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "plan_limits", True)
    owner = await signup(client, mailbox)
    h = owner.headers

    async def status(method: str, path: str, body: dict[str, Any] | None = None) -> int:
        return (await client.request(method, path, headers=h, json=body)).status_code

    grant = {"email": "cfo@example.com", "role": "group_finance", "companies": []}
    # Free: CRM, HR and the Portfolio overview; paid workspaces and features are refused.
    me = (await client.get("/v1/me", headers=h)).json()
    assert me["locked"]["finance_accounting"] == "Startup"
    assert me["locked"]["compliance"] == "Growth" and "crm_sales" not in me["locked"]
    refused = await client.post("/v1/workspaces", headers=h, json={"type": "finance_accounting"})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "plan_limit"
    assert "Upgrade to Startup" in refused.json()["error"]["message"]
    assert await status("POST", "/v1/workspaces", {"type": "hr_people"}) == 201
    assert await status("GET", "/v1/portfolio/intercompany") == 409
    assert await status("GET", "/v1/portfolio/compliance/register") == 409
    assert await status("POST", "/v1/portfolio/access", grant) == 409
    assert await status("PUT", "/v1/portfolio/digest", {"enabled": True}) == 409
    assert await status("PUT", "/v1/portfolio/alerts", {"enabled": True}) == 409
    # What every plan has, and turning a paid email off, stay open: the Overview's last 30 days
    # and the Business Overview's last 7 months; weeks and longer ranges are Analytics.
    for path in (
        "/v1/portfolio/summary",
        "/v1/portfolio/trends",
        "/v1/portfolio/trends?unit=day&count=30",
        "/v1/portfolio/trends?unit=month&count=7",
        "/v1/portfolio/access",
    ):
        assert await status("GET", path) == 200, path
    analytics = (
        "/v1/portfolio/trends?unit=month&count=25",
        "/v1/portfolio/trends?months=12",
        "/v1/portfolio/trends?unit=week&count=104",
        "/v1/portfolio/trends?unit=day&count=60",
    )
    for path in analytics:
        assert await status("GET", path) == 409, path
    assert await status("PUT", "/v1/portfolio/digest", {"enabled": False}) == 200

    # Startup: every workspace and group finance; compliance and sharing are Growth.
    assert await status("PUT", "/v1/billing/plan", {"plan": "startup"}) == 200
    assert await status("POST", "/v1/workspaces", {"type": "finance_accounting"}) == 201
    assert await status("GET", "/v1/portfolio/intercompany") == 200
    for path in analytics:
        assert await status("GET", path) == 200, path
    assert await status("PUT", "/v1/portfolio/digest", {"enabled": True}) == 200
    assert await status("GET", "/v1/portfolio/compliance/register") == 409
    assert set((await client.get("/v1/me", headers=h)).json()["locked"]) == {
        "compliance",
        "red_alerts",
        "board_pack",
        "portfolio_roles",
    }

    # Growth: everything.
    assert await status("PUT", "/v1/billing/plan", {"plan": "growth"}) == 200
    assert await status("GET", "/v1/portfolio/compliance/register") == 200
    assert await status("POST", "/v1/portfolio/access", grant) == 200
    assert (await client.get("/v1/me", headers=h)).json()["locked"] == {}

    # Back to Free: a workspace already on stays on, with its records; a new one is refused.
    assert await status("PUT", "/v1/billing/plan", {"plan": "free", "keep": []}) == 200
    kinds = {w["type"]: w["status"] for w in (await client.get("/v1/workspaces", headers=h)).json()}
    assert kinds["finance_accounting"] == "active"
    assert await status("POST", "/v1/workspaces", {"type": "projects_delivery"}) == 409


async def test_a_paid_plan_is_bought_through_razorpay(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_key")
    monkeypatch.setattr(settings, "razorpay_key_secret", SecretStr("key-secret"))
    monkeypatch.setattr(settings, "razorpay_webhook_secret", SecretStr("hook-secret"))
    orders = iter(["order_A1", "order_B2"])
    made: list[tuple[int, dict[str, str]]] = []

    async def fake_order(amount: int, receipt: str, notes: dict[str, str]) -> str:
        made.append((amount, notes))
        return next(orders)

    monkeypatch.setattr(billing, "_create_order", fake_order)
    owner = await signup(client, mailbox)
    assert (await client.get("/v1/billing", headers=owner.headers)).json()["payments"] == "razorpay"

    order = await client.post(
        "/v1/billing/checkout", headers=owner.headers, json={"plan": "startup"}
    )
    assert order.status_code == 200, order.text
    body = order.json()
    assert body["keyId"] == "rzp_test_key" and body["orderId"] == "order_A1"
    assert body["amount"] == 235882 and made[0][0] == 235882 and made[0][1]["plan"] == "startup"
    assert "secret" not in order.text

    def sign(message: str, secret: str) -> str:
        return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()

    forged = await client.post(
        "/v1/billing/checkout/verify",
        headers=owner.headers,
        json={"orderId": "order_A1", "paymentId": "pay_1", "signature": "0" * 64},
    )
    assert forged.status_code == 400
    assert (await client.get("/v1/billing", headers=owner.headers)).json()["plan"] == "free"

    paid = await client.post(
        "/v1/billing/checkout/verify",
        headers=owner.headers,
        json={
            "orderId": "order_A1",
            "paymentId": "pay_1",
            "signature": sign("order_A1|pay_1", "key-secret"),
        },
    )
    assert paid.status_code == 200, paid.text
    view = paid.json()
    assert view["plan"] == "startup" and view["renewsOn"] is not None
    invoice = view["invoices"][0]
    assert invoice["sample"] is False and invoice["status"] == "paid"
    assert invoice["total"] == "2358.82" and invoice["gst"] == "359.82"

    # The webhook for a second order settles it once, however often Razorpay sends it.
    second = await client.post(
        "/v1/billing/checkout", headers=owner.headers, json={"plan": "growth"}
    )
    assert second.json()["orderId"] == "order_B2"
    event = json.dumps(
        {
            "event": "payment.captured",
            "payload": {
                "payment": {"entity": {"id": "pay_2", "order_id": "order_B2", "amount": 707882}}
            },
        }
    )
    unsigned = await client.post(
        "/v1/billing/razorpay/webhook",
        content=event,
        headers={"X-Razorpay-Signature": "wrong", "Content-Type": "application/json"},
    )
    assert unsigned.status_code == 400
    for _ in range(2):
        hook = await client.post(
            "/v1/billing/razorpay/webhook",
            content=event,
            headers={
                "X-Razorpay-Signature": sign(event, "hook-secret"),
                "Content-Type": "application/json",
            },
        )
        assert hook.status_code == 204, hook.text
    after = (await client.get("/v1/billing", headers=owner.headers)).json()
    assert after["plan"] == "growth"
    assert [item["plan"] for item in after["invoices"] if not item["sample"]].count("Growth") == 1

    # Someone else cannot confirm the Owner's order.
    member = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    stolen = await client.post(
        "/v1/billing/checkout/verify",
        headers=member,
        json={
            "orderId": "order_A1",
            "paymentId": "pay_1",
            "signature": sign("order_A1|pay_1", "key-secret"),
        },
    )
    assert stolen.status_code == 404


@pytest.mark.parametrize(
    ("status", "words"), [(401, "Payments are not available"), (503, "Try again.")]
)
async def test_a_refused_order_is_logged_and_says_whether_to_try_again(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status: int,
    words: str,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_key")
    monkeypatch.setattr(settings, "razorpay_key_secret", SecretStr("key-secret"))
    answer = {"error": {"code": "BAD_REQUEST_ERROR", "description": "Authentication failed"}}
    real = httpx.AsyncClient

    def razorpay(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=answer)))

    monkeypatch.setattr(billing.httpx, "AsyncClient", razorpay)
    owner = await signup(client, mailbox)
    caplog.set_level("WARNING")
    order = await client.post(
        "/v1/billing/checkout", headers=owner.headers, json={"plan": "startup"}
    )
    assert order.status_code == 502 and words in order.json()["error"]["message"]
    logged = [m for m in caplog.messages if "razorpay_order_refused" in m]
    assert logged and f'"status": {status}' in logged[0] and "Authentication failed" in logged[0]
    assert "key-secret" not in " ".join(caplog.messages)
    assert (await client.get("/v1/billing", headers=owner.headers)).json()["plan"] == "free"


async def test_moving_down_archives_what_does_not_fit_and_refunds_the_unused_days(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_key")
    monkeypatch.setattr(settings, "razorpay_key_secret", SecretStr("key-secret"))
    refunds: list[tuple[str, int]] = []

    async def fake_order(amount: int, receipt: str, notes: dict[str, str]) -> str:
        return "order_G1"

    async def fake_refund(payment_id: str, paise: int) -> str:
        refunds.append((payment_id, paise))
        return "rfnd_1"

    monkeypatch.setattr(billing, "_create_order", fake_order)
    monkeypatch.setattr(change, "_refund_payment", fake_refund)
    owner = await signup(client, mailbox)
    for name in ("Pune Retail", "Surat Exports"):
        added = await client.post(
            "/v1/portfolio/companies", headers=owner.headers, json={"name": name}
        )
        assert added.status_code == 201, added.text
    members = [
        await accept_new(client, await invite(client, mailbox, owner, f"m{n}@example.com"))
        for n in range(3)
    ]
    await invite(client, mailbox, owner, "late@example.com")

    # Growth, bought through Razorpay, so this month is a paid invoice with its payment.
    await client.post("/v1/billing/checkout", headers=owner.headers, json={"plan": "growth"})
    signature = hmac.new(b"key-secret", b"order_G1|pay_G1", hashlib.sha256).hexdigest()
    paid = await client.post(
        "/v1/billing/checkout/verify",
        headers=owner.headers,
        json={"orderId": "order_G1", "paymentId": "pay_G1", "signature": signature},
    )
    assert paid.status_code == 200, paid.text
    invoice = paid.json()["invoices"][0]
    period = (
        date.fromisoformat(invoice["periodEnd"]) - date.fromisoformat(invoice["periodStart"])
    ).days + 1

    # Free holds one company and three people: the session's company stays, and choosing another
    # as well is too many.
    other = next(
        item["id"]
        for item in (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()[
            "companies"
        ]
        if item["name"] == "Pune Retail"
    )
    too_many = await client.get(
        f"/v1/billing/preview?plan=free&keep={other}", headers=owner.headers
    )
    assert too_many.status_code == 422
    # A CA shared only Pune Retail loses it with the company, and the popup says so by name.
    shared = await client.post(
        "/v1/portfolio/access",
        headers=owner.headers,
        json={"email": "ca@example.com", "role": "group_analyst", "companies": [other]},
    )
    assert shared.status_code in (200, 201), shared.text
    await client.post(
        f"/v1/invitations/{mailbox.token('ca@example.com', 'invite')}/accept",
        json={"name": "Mehta and Co", "password": "Correct-Horse-9!"},
    )
    seen = (await client.get("/v1/billing/preview?plan=free", headers=owner.headers)).json()
    assert [item["name"] for item in seen["archiveCompanies"]] == ["Pune Retail", "Surat Exports"]
    assert seen["loseAccess"] == [{"name": "Mehta and Co", "company": "Pune Retail"}]
    assert [item["name"] for item in seen["withdrawInvitations"]] == ["late@example.com"]
    # Owner, three members and an invitation are five seats: the invitation goes, then one member.
    assert len(seen["archivePeople"]) == 1
    refund = seen["refund"]
    assert refund["method"] == "razorpay" and refund["daysUsed"] == 1
    assert refund["daysTotal"] == period and refund["daysUnused"] == period - 1
    expected = 707882 * (period - 1) // period
    assert refund["amount"] == f"{expected / 100:.2f}"

    moved = await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "free"})
    assert moved.status_code == 200, moved.text
    after = moved.json()
    assert after["plan"] == "free"
    assert [item["name"] for item in after["archived"]] == ["Pune Retail", "Surat Exports"]
    assert (
        after["refunds"][0]["status"] == "refunded"
        and after["refunds"][0]["amount"] == refund["amount"]
    )
    assert refunds == [("pay_G1", expected)]
    summary = (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()
    assert len(summary["companies"]) == 1 and summary["companies"][0]["current"] is True
    # The newest member is archived and can no longer get in; the others can.
    assert (await client.get("/v1/me", headers=members[2])).status_code == 403
    assert (await client.get("/v1/me", headers=members[0])).status_code == 200

    # Moving up again brings back the companies and the member; nothing was lost.
    back = await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "growth"})
    assert back.json()["archived"] == []
    assert (
        len((await client.get("/v1/portfolio/summary", headers=owner.headers)).json()["companies"])
        == 3
    )
    assert (await client.get("/v1/me", headers=members[2])).status_code == 200


async def test_invoices_carry_both_gstins_the_sac_and_the_place_of_supply(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "janus_gstin", "29AAACJ1234K1Z5")
    monkeypatch.setattr(settings, "janus_state_code", "29")
    owner = await signup(client, mailbox)
    await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "growth"})
    await client.post("/v1/billing/sample-invoices", headers=owner.headers, json={"months": 1})
    before = (await client.get("/v1/billing", headers=owner.headers)).json()
    # A sample month never bills days an invoice already covers.
    spans = sorted((item["periodStart"], item["periodEnd"]) for item in before["invoices"])
    assert all(end < start for (_, end), (start, _) in zip(spans, spans[1:], strict=False))
    assert before["billTo"] is None and before["seller"]["gstin"] == "29AAACJ1234K1Z5"
    assert before["seller"]["sac"] and before["invoices"][0]["igst"] is None

    bad = await client.put(
        "/v1/billing/details",
        headers=owner.headers,
        json={"legalName": "Malhotra Textiles Pvt Ltd", "gstin": "27BAD", "stateCode": "27"},
    )
    assert bad.status_code == 422
    # The GSTIN decides the state: Maharashtra, another state than Janus's, so IGST.
    saved = await client.put(
        "/v1/billing/details",
        headers=owner.headers,
        json={
            "legalName": "Malhotra Textiles Pvt Ltd",
            "gstin": "27AAPFU0939F1ZV",
            "stateCode": "29",
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["billTo"]["stateCode"] == "27" and body["billTo"]["gstin"] == "27AAPFU0939F1ZV"
    # Invoices already issued keep what they were issued with: no buyer, so no split.
    assert all(item["issuedDetails"] and item["billTo"] is None for item in body["invoices"])
    assert all(item["igst"] is None and item["cgst"] is None for item in body["invoices"])

    async def new_invoice() -> dict[str, Any]:
        """Moves down and up again, which issues a fresh month on Growth."""
        await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "startup"})
        moved = await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "growth"})
        assert moved.status_code == 200, moved.text
        newest: dict[str, Any] = max(moved.json()["invoices"], key=lambda item: item["number"])
        return newest

    # A new invoice names the buyer: Maharashtra, another state than Janus's, so IGST.
    maharashtra = await new_invoice()
    assert maharashtra["billTo"]["gstin"] == "27AAPFU0939F1ZV"
    assert maharashtra["igst"] == maharashtra["gst"] and maharashtra["cgst"] is None

    # Moving within Janus's state splits the GST into CGST and SGST on invoices from then on...
    local = await client.put(
        "/v1/billing/details",
        headers=owner.headers,
        json={"legalName": "Malhotra Textiles Pvt Ltd", "stateCode": "29"},
    )
    assert local.status_code == 200
    karnataka = await new_invoice()
    assert karnataka["igst"] is None and karnataka["billTo"]["gstin"] is None
    assert float(karnataka["cgst"]) + float(karnataka["sgst"]) == float(karnataka["gst"])
    # ...and leaves the Maharashtra invoice as it was issued, as does a change to Janus's own GSTIN.
    monkeypatch.setattr(settings, "janus_gstin", "29AAACJ9999K1Z5")
    after = (await client.get("/v1/billing", headers=owner.headers)).json()
    kept = next(item for item in after["invoices"] if item["number"] == maharashtra["number"])
    assert kept["billTo"]["gstin"] == "27AAPFU0939F1ZV" and kept["igst"] == kept["gst"]
    assert kept["seller"]["gstin"] == "29AAACJ1234K1Z5"
    assert after["seller"]["gstin"] == "29AAACJ9999K1Z5"

    # Only an Owner keeps the account's billing details.
    member = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    refused = await client.put(
        "/v1/billing/details",
        headers=member,
        json={"legalName": "Someone Else", "stateCode": "29"},
    )
    assert refused.status_code == 403


async def test_a_new_invoice_never_repeats_a_number_after_one_is_removed(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "startup"})
    await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "growth"})
    first = (await client.get("/v1/billing", headers=owner.headers)).json()["invoices"]
    numbers = sorted(item["number"] for item in first)
    assert len(numbers) == 2
    # The older invoice is removed (as a sample can be); a count would hand out the newer number.
    async with admin_engine.begin() as db:
        await db.execute(
            text("DELETE FROM account_invoices WHERE number = :number"), {"number": numbers[0]}
        )
    await client.put("/v1/billing/plan", headers=owner.headers, json={"plan": "startup"})
    after = (await client.get("/v1/billing", headers=owner.headers)).json()["invoices"]
    kept = [item["number"] for item in after]
    assert len(kept) == len(set(kept)) == 2
    assert max(kept) > numbers[1]
