"""Quotes, finished (docs/research/crm-quotes.md P0-1 to P0-9 and the P1 reminders and duplicate):
GST maths shared with Finance, editing on the quote, frozen sent versions and the PDF, sending by
email and WhatsApp, discount approval, the customer's link, expiry and reminders, and CRM scope."""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import date, timedelta
from decimal import Decimal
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

from janus_api.core import blobstore, gst
from janus_api.crm.quotes import fy_label
from janus_api.crm.quotes import today as ist_today
from janus_api.crm.quotes_jobs import expire_once, remind_once
from janus_api.finance.records import LineIn, _line_figures
from janus_api.whatsapp import providers
from janus_api.whatsapp.providers import email as email_provider
from janus_api.whatsapp.schemas import TemplateOut
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

MAHARASHTRA = "27AAPFU0939F1ZV"
KARNATAKA = "29AAPFU0939F1ZR"
SERIES = f"QT/{fy_label(ist_today())}"


@pytest.fixture(autouse=True)
def files(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))


@pytest.fixture(autouse=True)
async def no_products_left(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """Products are not cleared between tests (crm_products is not truncated), so remove ours."""
    yield
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE crm_deal_items SET product_id = NULL"))
        await db.execute(text("UPDATE crm_quote_items SET product_id = NULL"))
        await db.execute(text("DELETE FROM crm_products"))


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """The worker's own restricted database login, as the real worker runs."""
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


# ---------------------------------------------------------------------------------------------
# GST maths: one function for quotes and invoices
# ---------------------------------------------------------------------------------------------

D = Decimal
# (quantity, unit price paise, discount kind, discount value, rate, within state)
# -> (taxable, cgst, sgst, igst)
GST_CASES = [
    # A 100.01 line at 18% within the state: 9.00 + 9.00, never 9.00 + 9.01.
    ((D(1), 10001, "pct", D(0), D(18), True), (10001, 900, 900, 0)),
    ((D(1), 10001, "pct", D(0), D(18), False), (10001, 0, 0, 1800)),
    # Odd paisa of tax: each half rounded on its own, always equal.
    ((D(1), 10005, "pct", D(0), D(5), True), (10005, 250, 250, 0)),
    ((D(1), 1, "pct", D(0), D(18), True), (1, 0, 0, 0)),
    ((D(1), 3, "pct", D(0), D(18), True), (3, 0, 0, 0)),
    ((D(1), 3, "pct", D(0), D(18), False), (3, 0, 0, 1)),
    # The 40% demerit slab and 0.25% (rough diamonds).
    ((D(2), 250000, "pct", D(0), D(40), True), (500000, 100000, 100000, 0)),
    ((D(1), 10000000, "pct", D(0), D("0.25"), True), (10000000, 12500, 12500, 0)),
    ((D(1), 10000000, "pct", D(0), D("0.25"), False), (10000000, 0, 0, 25000)),
    # A half-paisa line rounds up; 33.33% off; a quantity of 0.01.
    ((D("0.5"), 1, "pct", D(0), D(18), False), (1, 0, 0, 0)),
    ((D(3), 3333, "pct", D("33.33"), D(18), True), (6666, 600, 600, 0)),
    ((D("0.01"), 999, "pct", D(0), D(5), True), (10, 0, 0, 0)),
    ((D("0.013"), 100000, "pct", D(0), D(12), False), (1300, 0, 0, 156)),
    # A one-crore line.
    ((D(1), 1000000000, "pct", D(10), D(18), True), (900000000, 81000000, 81000000, 0)),
    # An amount off rather than a percentage.
    ((D(4), 125050, "amount", D("200.50"), D(28), False), (480150, 0, 0, 134442)),
    ((D(1), 99, "pct", D(0), D(3), True), (99, 1, 1, 0)),
    ((D("1.5"), 33333, "pct", D("1.5"), D("1.5"), True), (49250, 369, 369, 0)),
]


@pytest.mark.parametrize(("line", "expected"), GST_CASES)
def test_gst_per_line_and_invoice_maths_agree(
    line: tuple[Decimal, int, str, Decimal, Decimal, bool], expected: tuple[int, int, int, int]
) -> None:
    qty, price, kind, value, rate, within = line
    priced = gst.price_lines([("item", qty, price, kind, value)], 0)[0]
    taxes, totals = gst.totals([(priced.taxable, rate)], "intra" if within else "inter")
    got = (totals.taxable, totals.cgst, totals.sgst, totals.igst)
    assert got == expected
    assert totals.cgst == totals.sgst
    # Finance's invoice line (rate before discount, the discount carried) gives the same.
    invoice = _line_figures(
        [
            LineIn(
                item="Line",
                hsn="9403",
                qty=qty,
                rate_paise=price,
                gst_rate=rate,
                discount_paise=priced.line_discount,
            )
        ],
        within,
        "b2b",
    )[0]
    assert (invoice.taxable, invoice.cgst, invoice.sgst, invoice.igst) == expected


def test_lut_supplies_carry_no_tax_and_say_why() -> None:
    _taxes, totals = gst.totals([(100000, D(18))], gst.mode("export_lut", False))
    assert totals.tax == 0 and totals.total == 100000
    assert "without payment of IGST" in gst.basis("sez_lut", True, "Maharashtra")
    # SEZ with tax is IGST even inside the seller's own state.
    assert gst.mode("sez_with_tax", True) == "inter"


def test_mixed_rates_give_a_summary_by_rate() -> None:
    _taxes, totals = gst.totals([(10000, D(18)), (5000, D(5)), (2000, D(18))], "intra")
    assert [(r.rate, r.taxable, r.cgst) for r in totals.by_rate] == [
        (D(5), 5000, 125),
        (D(18), 12000, 1080),
    ]


def test_a_quote_discount_is_shared_before_tax_like_line_discounts() -> None:
    lines = [("item", D(1), 30000, "pct", D(0)), ("item", D(1), 10000, "pct", D(0))]
    shared = gst.price_lines(lines, 4000)
    assert [p.taxable for p in shared] == [27000, 9000]
    by_line = gst.price_lines(
        [("item", D(1), 30000, "pct", D(10)), ("item", D(1), 10000, "pct", D(10))], 0
    )
    assert [p.taxable for p in by_line] == [27000, 9000]
    # Shares always add up exactly, and freight is never discounted.
    odd = gst.price_lines(
        [("item", D(1), 101, "pct", D(0))] * 3 + [("charge", D(1), 5000, "pct", D(0))], 100
    )
    assert sum(p.quote_discount for p in odd) == 100 and odd[3].taxable == 5000


# ---------------------------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------------------------


async def _deal(
    client: httpx.AsyncClient,
    who: dict[str, str],
    key: str,
    *,
    company: str = "Acme Traders",
    email: str | None = None,
) -> str:
    lead = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": key},
        json={
            "name": f"Ravi {key}",
            "phone": f"9000{abs(hash(key)) % 1000000:06d}",
            "company": company,
            **({"email": email} if email else {}),
        },
    )
    assert lead.status_code in (200, 201), lead.text
    deal = await client.post(
        f"/v1/leads/{lead.json()['id']}/deal",
        headers=who,
        json={"name": f"Order {key}", "amount": "0", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    return str(deal.json()["id"])


async def _item(client: httpx.AsyncClient, who: dict[str, str], deal_id: str, **item: Any) -> None:
    body = {"description": "Steel racks", "quantity": "2", "unitPrice": "1000.00", "gstRate": 18}
    body.update(item)
    made = await client.post(f"/v1/deals/{deal_id}/items", headers=who, json=body)
    assert made.status_code == 201, made.text


async def _seller(admin_engine: AsyncEngine, owner: Account, gstin: str = MAHARASHTRA) -> None:
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO compliance_profiles (tenant_id, gstin, gst_filing, tds, pf_esi,"
                " company, updated_by) VALUES (:t, :g, 'monthly', false, false, true, :u)"
            ),
            {"t": owner.tenant_id, "g": gstin, "u": owner.user_id},
        )


async def _buyer(client: httpx.AsyncClient, owner: Account, gstin: str) -> None:
    for account in (await client.get("/v1/accounts", headers=owner.headers)).json():
        saved = await client.patch(
            f"/v1/accounts/{account['id']}", headers=owner.headers, json={"gstin": gstin}
        )
        assert saved.status_code == 200, saved.text


async def _quote(
    client: httpx.AsyncClient, who: dict[str, str], deal_id: str, **body: Any
) -> dict[str, Any]:
    made = await client.post(f"/v1/deals/{deal_id}/quote", headers=who, json=body)
    assert made.status_code == 201, made.text
    return dict(made.json())


def _edit(quote: dict[str, Any], **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "lockVersion": quote["lockVersion"],
        "title": quote["title"],
        "validUntil": quote["validUntil"],
        "notes": quote["notes"],
        "terms": quote["terms"],
        "paymentTerms": quote["paymentTerms"],
        "deliveryTerms": quote["deliveryTerms"],
        "supplyType": quote["supplyType"],
        "billTo": {
            k: quote["billTo"][k]
            for k in (
                "name",
                "company",
                "address",
                "city",
                "state",
                "pin",
                "gstin",
                "email",
                "phone",
            )
        },
        "quoteDiscount": quote["quoteDiscount"],
        "lines": [
            {
                "kind": line["kind"],
                "description": line["description"],
                "hsn": line["hsn"],
                "unit": line["unit"],
                "quantity": line["quantity"],
                "unitPrice": line["unitPrice"],
                "discountKind": line["discountKind"],
                "discountValue": line["discountValue"],
                "gstRate": line["gstRate"],
            }
            for line in quote["items"]
        ],
    }
    body.update(changes)
    return body


async def _send_manual(client: httpx.AsyncClient, who: dict[str, str], quote_id: str) -> str:
    sent = await client.post(
        f"/v1/quotes/{quote_id}/send", headers=who, json={"channel": "manual", "note": "By hand"}
    )
    assert sent.status_code == 200, sent.text
    return str(sent.json()["link"]).rsplit("/", 1)[1]


async def _accept(client: httpx.AsyncClient, who: dict[str, str], quote_id: str) -> httpx.Response:
    return await client.patch(
        f"/v1/quotes/{quote_id}",
        headers=who,
        json={"status": "accepted", "note": "Said yes on the phone"},
    )


# ---------------------------------------------------------------------------------------------
# P0-2 / P0-3: GST on the quote, editing, numbering
# ---------------------------------------------------------------------------------------------


async def test_quote_gst_state_split_supply_type_and_place_of_supply(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await _seller(admin_engine, owner)
    deal_id = await _deal(client, owner.headers, "gst-1")
    await _item(client, owner.headers, deal_id, hsn="998314")
    await _item(client, owner.headers, deal_id, description="Laptop", hsn="8471", quantity="1")
    await _buyer(client, owner, KARNATAKA)
    across = await _quote(client, owner.headers, deal_id)
    assert across["number"] == f"{SERIES}/0001"
    assert across["posLabel"] == "Karnataka (29)" and across["supplyType"] == "b2b"
    assert (across["cgst"], across["sgst"], across["igst"]) == ("0.00", "0.00", "540.00")

    # The customer's GSTIN is corrected to Maharashtra: revising recomputes the split.
    await _send_manual(client, owner.headers, across["id"])
    await _buyer(client, owner, MAHARASHTRA)
    revised = await client.post(f"/v1/quotes/{across['id']}/revise", headers=owner.headers, json={})
    assert revised.status_code == 201, revised.text
    body = revised.json()
    assert body["version"] == 2 and body["posStateCode"] == "27"
    assert body["cgst"] == body["sgst"] == "270.00" and body["igst"] == "0.00"
    assert [r["rate"] for r in body["taxSummary"]] == ["18"]

    # Export under LUT: no tax, and the document says why.
    edited = await client.put(
        f"/v1/quotes/{body['id']}",
        headers=owner.headers,
        json=_edit(body, supplyType="export_lut"),
    )
    assert edited.status_code == 200, edited.text
    lut = edited.json()
    assert lut["total"] == lut["taxable"] == "3000.00" and lut["posStateCode"] == "96"
    doc = (await client.get(f"/v1/quotes/{body['id']}/document", headers=owner.headers)).json()
    assert "without payment of IGST" in doc["document"]["legend"]


async def test_a_sent_quote_keeps_the_place_of_supply_words_it_was_issued_with(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await _seller(admin_engine, owner)
    deal_id = await _deal(client, owner.headers, "pos-1")
    await _item(client, owner.headers, deal_id, hsn="998314")
    await _buyer(client, owner, MAHARASHTRA)
    quote = await _quote(client, owner.headers, deal_id)
    await _send_manual(client, owner.headers, quote["id"])
    issued = quote["gstBasis"]
    assert "Maharashtra" in issued
    # The company moves state: the sent quote's screen still says what its document says.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE compliance_profiles SET gstin = :g WHERE tenant_id = :t"),
            {"g": KARNATAKA, "t": owner.tenant_id},
        )
    got = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    doc = (await client.get(f"/v1/quotes/{quote['id']}/document", headers=owner.headers)).json()
    assert got["gstBasis"] == doc["document"]["gstBasis"] == issued


async def test_editing_a_draft_lines_discount_charges_and_locks(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await _seller(admin_engine, owner)
    deal_id = await _deal(client, owner.headers, "edit-1")
    await _item(client, owner.headers, deal_id, hsn="9403", unit="nos")
    await _buyer(client, owner, MAHARASHTRA)
    quote = await _quote(client, owner.headers, deal_id)
    assert quote["items"][0]["unit"] == "NOS"
    lines = [
        {
            "description": "Steel racks",
            "hsn": "9403",
            "unit": "NOS",
            "quantity": "3",
            "unitPrice": "10000.00",
            "gstRate": "18",
        },
        {
            "description": "Cushions",
            "hsn": "9404",
            "unit": "NOS",
            "quantity": "10",
            "unitPrice": "999.99",
            "discountKind": "amount",
            "discountValue": "99.90",
            "gstRate": "5",
        },
        {
            "kind": "charge",
            "description": "Freight",
            "hsn": "996511",
            "quantity": "1",
            "unitPrice": "1500.00",
            "gstRate": "18",
        },
    ]
    ship = {"name": "Warehouse", "address": "Plot 4, MIDC", "city": "Pune", "state": "Maharashtra"}
    saved = await client.put(
        f"/v1/quotes/{quote['id']}",
        headers=owner.headers,
        json=_edit(quote, lines=lines, quoteDiscount="4000.00", shipTo=ship, title="Racks"),
    )
    assert saved.status_code == 200, saved.text
    q = saved.json()
    # Items 30000 + (9999.90 - 99.90): the 4000 is shared 30000:9900 before tax; freight is not.
    taxable = [line["taxable"] for line in q["items"]]
    assert taxable == ["26992.48", "8907.52", "1500.00"]
    assert q["taxable"] == "37400.00" and q["discount"] == "4099.90"
    assert q["cgst"] == q["sgst"]
    assert q["shipTo"]["city"] == "Pune" and q["lockVersion"] == quote["lockVersion"] + 1

    stale = await client.put(f"/v1/quotes/{quote['id']}", headers=owner.headers, json=_edit(quote))
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_quote"
    past = await client.put(
        f"/v1/quotes/{quote['id']}",
        headers=owner.headers,
        json=_edit(q, validUntil=(ist_today() - timedelta(days=1)).isoformat()),
    )
    assert past.status_code == 422 and past.json()["error"]["code"] == "validity_in_past"

    await _send_manual(client, owner.headers, quote["id"])
    locked = await client.put(f"/v1/quotes/{quote['id']}", headers=owner.headers, json=_edit(q))
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "quote_not_draft"

    # Accepting wins the deal at the taxable value.
    assert (await _accept(client, owner.headers, quote["id"])).status_code == 200
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    assert deal["stage"] == "won" and deal["amount"] == "37400.00"


async def test_forty_percent_products_and_decimal_rates(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    product = await client.post(
        "/v1/products",
        headers=owner.headers,
        json={"name": "Aerated drink case", "unitPrice": "500", "hsn": "2202", "taxPct": 40},
    )
    assert product.status_code == 201, product.text
    bad = await client.post(
        "/v1/products", headers=owner.headers, json={"name": "Odd", "unitPrice": "1", "taxPct": 7}
    )
    assert bad.status_code == 422
    deal_id = await _deal(client, owner.headers, "rate-1")
    made = await client.post(
        f"/v1/deals/{deal_id}/items",
        headers=owner.headers,
        json={"productId": product.json()["id"], "unitPrice": "500", "quantity": "2"},
    )
    assert made.status_code == 201 and made.json()["gstRate"] == "40.00", made.text
    await _item(client, owner.headers, deal_id, description="Diamond", gstRate="0.25", hsn="7102")
    quote = await _quote(client, owner.headers, deal_id, sameState=False)
    assert [line["gstRate"] for line in quote["items"]] == ["40.00", "0.25"]
    assert quote["igst"] == "405.00"  # 1000 x 40% + 2000 x 0.25%


async def test_numbers_are_unique_under_concurrent_creation(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deals = []
    for n in range(10):
        deal_id = await _deal(client, owner.headers, f"conc-{n}")
        await _item(client, owner.headers, deal_id, hsn="9403")
        deals.append(deal_id)
    made = await asyncio.gather(
        *[
            client.post(f"/v1/deals/{d}/quote", headers=owner.headers, json={"sameState": True})
            for d in deals * 2
        ]
    )
    assert all(r.status_code == 201 for r in made), [r.text for r in made if r.status_code != 201]
    numbers = {r.json()["number"] for r in made}
    assert numbers == {f"{SERIES}/{n:04d}" for n in range(1, 21)}


# ---------------------------------------------------------------------------------------------
# P0-1: the two dead-ends and validity
# ---------------------------------------------------------------------------------------------


async def test_hsn_is_needed_to_send_and_can_be_fixed_on_an_accepted_quote(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    deal_id = await _deal(client, owner.headers, "hsn-1")
    await _item(client, owner.headers, deal_id, description="Consulting", quantity="1")
    quote = await _quote(client, owner.headers, deal_id, sameState=True)

    # Not GST-registered yet: it can be accepted, but the invoice needs the code.
    assert (await _accept(client, owner.headers, quote["id"])).status_code == 200
    today = date.today().isoformat()
    path = f"/v1/finance/invoices/from-quote/{quote['id']}"
    body = {"invoice_date": today, "due_date": today}
    refused = await client.post(path, headers=owner.headers, json=body)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "hsn_missing"
    assert "Fix HSN" in refused.json()["error"]["message"]
    shown = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    assert "fix_hsn" in shown["allowedActions"] and "invoice" not in shown["allowedActions"]

    item = shown["items"][0]["id"]
    fix = f"/v1/quotes/{quote['id']}/items/{item}/hsn"
    assert (await client.patch(fix, headers=rep, json={"hsn": "998311"})).status_code == 403
    fixed = await client.patch(fix, headers=owner.headers, json={"hsn": "998311"})
    assert fixed.status_code == 200 and fixed.json()["total"] == shown["total"]
    events = (await client.get(f"/v1/quotes/{quote['id']}/events", headers=owner.headers)).json()
    assert events[0]["kind"] == "hsn_corrected" and events[0]["details"]["to"] == "998311"

    made = await client.post(path, headers=owner.headers, json=body)
    assert made.status_code == 201, made.text
    assert made.json()["total_paise"] == int(Decimal(shown["total"]) * 100)

    # Once the company is GST-registered, a line without a code stops send and accept.
    await _seller(admin_engine, owner)
    other = await _deal(client, owner.headers, "hsn-2")
    await _item(client, owner.headers, other, description="Consulting", quantity="1")
    second = await _quote(client, owner.headers, other, sameState=True)
    assert second["blockers"][0] == {
        "code": "hsn_missing",
        "message": "Line 1 needs an HSN/SAC code.",
    }
    accept = await _accept(client, owner.headers, second["id"])
    assert accept.status_code == 422 and accept.json()["error"]["code"] == "hsn_missing"
    send = await client.post(
        f"/v1/quotes/{second['id']}/send", headers=owner.headers, json={"channel": "manual"}
    )
    assert send.status_code == 422 and send.json()["error"]["code"] == "hsn_missing"


async def test_reopening_a_won_deal_cancels_its_quote_or_is_refused_once_invoiced(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner.headers, "reopen-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    first = await _quote(client, owner.headers, deal_id, sameState=True)
    assert (await _accept(client, owner.headers, first["id"])).status_code == 200
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    reopened = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={
            "name": deal["name"],
            "amount": deal["amount"],
            "stage": "new",
            "version": deal["version"],
        },
    )
    assert reopened.status_code == 200, reopened.text
    gone = (await client.get(f"/v1/quotes/{first['id']}", headers=owner.headers)).json()
    assert gone["status"] == "cancelled" and gone["cancelReason"] == "deal reopened"
    second = await _quote(client, owner.headers, deal_id, sameState=True)
    assert (await _accept(client, owner.headers, second["id"])).status_code == 200

    today = date.today().isoformat()
    invoice = await client.post(
        f"/v1/finance/invoices/from-quote/{second['id']}",
        headers=owner.headers,
        json={"invoice_date": today, "due_date": today},
    )
    assert invoice.status_code == 201, invoice.text
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    refused = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={
            "name": deal["name"],
            "amount": deal["amount"],
            "stage": "new",
            "version": deal["version"],
        },
    )
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "quote_invoiced"
    assert invoice.json()["number"] in refused.json()["error"]["message"]


async def test_validity_is_enforced(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner.headers, "valid-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    yesterday = (ist_today() - timedelta(days=1)).isoformat()
    past = await client.post(
        f"/v1/deals/{deal_id}/quote",
        headers=owner.headers,
        json={"sameState": True, "validUntil": yesterday},
    )
    assert past.status_code == 422
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    assert quote["validUntil"] == (ist_today() + timedelta(days=15)).isoformat()
    await _send_manual(client, owner.headers, quote["id"])
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_quotes SET valid_until = :d WHERE id = :q"),
            {"d": ist_today() - timedelta(days=1), "q": int(quote["id"])},
        )
    late = await _accept(client, owner.headers, quote["id"])
    assert late.status_code == 409 and late.json()["error"]["code"] == "quote_expired"
    revised = await client.post(f"/v1/quotes/{quote['id']}/revise", headers=owner.headers, json={})
    assert revised.status_code == 201
    assert revised.json()["validUntil"] >= ist_today().isoformat()


# ---------------------------------------------------------------------------------------------
# P0-4: frozen document and PDF
# ---------------------------------------------------------------------------------------------


async def test_a_sent_version_is_frozen_with_its_pdf_and_date(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await _seller(admin_engine, owner)
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO company_registrations (tenant_id, legal_name, pan, registered_address,"
                " city, state, directors, updated_by) VALUES (:t, 'Mumbai Traders Pvt Ltd',"
                " 'AAPFU0939F', '1 Marine Drive', 'Mumbai', 'Maharashtra', '[]', :u)"
            ),
            {"t": owner.tenant_id, "u": owner.user_id},
        )
    deal_id = await _deal(client, owner.headers, "doc-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    await _buyer(client, owner, KARNATAKA)
    quote = await _quote(client, owner.headers, deal_id)
    draft = (await client.get(f"/v1/quotes/{quote['id']}/document", headers=owner.headers)).json()
    assert draft["frozen"] is False and draft["document"]["issuedOn"] is None
    assert draft["document"]["bank"] is None  # never invented
    draft_pdf = await client.get(f"/v1/quotes/{quote['id']}/pdf", headers=owner.headers)
    assert draft_pdf.content.startswith(b"%PDF")

    await _send_manual(client, owner.headers, quote["id"])
    sent = (await client.get(f"/v1/quotes/{quote['id']}/document", headers=owner.headers)).json()
    assert sent["frozen"] is True and len(sent["sha256"]) == 64
    doc = sent["document"]
    assert doc["issuedOn"] == ist_today().isoformat()
    assert doc["seller"]["pan"] == "AAPFU0939F" and doc["seller"]["address"] == "1 Marine Drive"
    assert doc["pos"]["label"] == "Karnataka (29)"
    assert doc["summary"] == [
        {"rate": "18", "taxable": "2000.00", "cgst": "0.00", "sgst": "0.00", "igst": "360.00"}
    ]
    pdf = await client.get(f"/v1/quotes/{quote['id']}/pdf", headers=owner.headers)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert f"{SERIES.replace('/', '-')}-0001.pdf" in pdf.headers["content-disposition"]

    # The company moves: what the customer was sent stays as it was.
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE company_registrations SET registered_address = '9 New Road'"))
    assert (await _accept(client, owner.headers, quote["id"])).status_code == 200
    again = (await client.get(f"/v1/quotes/{quote['id']}/document", headers=owner.headers)).json()
    assert again["sha256"] == sent["sha256"]
    assert again["document"]["seller"]["address"] == "1 Marine Drive"
    assert again["document"]["issuedOn"] == ist_today().isoformat()
    versions = (
        await client.get(f"/v1/quotes/{quote['id']}/versions", headers=owner.headers)
    ).json()
    assert versions[0]["sent"] is True and versions[0]["total"] == "2360.00"


async def test_every_sent_version_gives_its_own_pdf_when_the_stored_file_is_gone(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    await _seller(admin_engine, owner)
    deal_id = await _deal(client, h, "doc-lost")
    await _item(client, h, deal_id, hsn="9403")
    quote = await _quote(client, h, deal_id, sameState=True)
    url = f"/v1/quotes/{quote['id']}/pdf"
    await _send_manual(client, h, quote["id"])
    revised = await client.post(f"/v1/quotes/{quote['id']}/revise", headers=h, json={})
    assert revised.status_code == 201, revised.text
    await _send_manual(client, h, quote["id"])
    sent = {v: (await client.get(f"{url}?version={v}", headers=h)).content for v in (1, 2)}
    assert sent[1].startswith(b"%PDF") and sent[1] != sent[2]

    # The company's details change after sending; then the files leave storage (lost, dropped).
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE compliance_profiles SET gstin = :g"), {"g": KARNATAKA})
        keys = (
            await db.execute(
                text("SELECT pdf_key FROM crm_quote_versions WHERE quote_id = :q"),
                {"q": int(quote["id"])},
            )
        ).scalars()
        for key in keys:
            await blobstore.delete(key)
    for v in (1, 2):
        lost = await client.get(f"{url}?version={v}", headers=h)
        assert lost.status_code == 200 and lost.content == sent[v], v
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_quote_versions SET pdf_key = NULL WHERE quote_id = :q"),
            {"q": int(quote["id"])},
        )
    for v in (1, 2):
        dropped = await client.get(f"{url}?version={v}", headers=h)
        assert dropped.status_code == 200 and dropped.content == sent[v], v
    # A version that was never sent has no PDF and says so.
    never = await client.get(f"{url}?version=3", headers=h)
    assert never.status_code == 404
    assert never.json()["error"]["message"] == "That version was never sent, so it has no PDF."


# ---------------------------------------------------------------------------------------------
# P0-5: sending
# ---------------------------------------------------------------------------------------------


class FakeSmtp:
    sent: list[Any] = []

    def send_message(self, message: Any) -> None:
        FakeSmtp.sent.append(message)

    def quit(self) -> None:
        return None


async def test_sending_by_email_queues_the_pdf_in_the_customers_chat(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    from janus_api.whatsapp.worker import run_once as send_once

    FakeSmtp.sent = []
    monkeypatch.setattr(email_provider, "_smtp", lambda account: FakeSmtp())
    owner = await signup(client, mailbox)
    inbox = await client.post(
        "/v1/whatsapp/numbers/email",
        headers=owner.headers,
        json={
            "label": "Sales mail",
            "address": "sales@shop.example",
            "fromName": "Shop Sales",
            "smtpHost": "smtp.example.com",
            "smtpPort": 587,
            "smtpUsername": "sales@shop.example",
            "smtpPassword": "app-password",
        },
    )
    assert inbox.status_code == 201, inbox.text
    deal_id = await _deal(client, owner.headers, "mail-1", email="ravi@buyer.example")
    await _item(client, owner.headers, deal_id, hsn="9403")
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    options = (
        await client.get(f"/v1/quotes/{quote['id']}/send-options", headers=owner.headers)
    ).json()
    mail = next(c for c in options["channels"] if c["channel"] == "email")
    assert mail["ready"] and options["email"] == "ravi@buyer.example"
    sent = await client.post(
        f"/v1/quotes/{quote['id']}/send",
        headers=owner.headers,
        json={"channel": "email", "numberId": mail["numberId"]},
    )
    assert sent.status_code == 200, sent.text
    out = sent.json()
    assert out["quote"]["status"] == "sent" and out["quote"]["sentChannel"] == "email"
    assert "/q/" in out["link"]
    messages = (
        await client.get(
            f"/v1/whatsapp/conversations/{out['conversationId']}/messages", headers=owner.headers
        )
    ).json()
    email_message = next(m for m in messages if m["kind"] == "email")
    assert (
        out["link"] in email_message["body"]
        and email_message["media"]["mimeType"] == "application/pdf"
    )
    assert any(m["direction"] == "system" and "sent by email" in m["body"] for m in messages)

    assert await send_once(worker)
    assert len(FakeSmtp.sent) == 1
    attachment = next(FakeSmtp.sent[0].iter_attachments())
    assert attachment.get_filename() == f"{SERIES.replace('/', '-')}-0001.pdf"
    assert attachment.get_content().startswith(b"%PDF")
    events = (await client.get(f"/v1/quotes/{quote['id']}/events", headers=owner.headers)).json()
    sent_event = next(e for e in events if e["kind"] == "sent")
    assert sent_event["channel"] == "email" and sent_event["delivery"] in ("accepted", "sent")

    # Someone who asked not to be contacted is not sent to.
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE contacts SET do_not_contact = true"))
    again = await client.post(
        f"/v1/quotes/{quote['id']}/send",
        headers=owner.headers,
        json={"channel": "email", "numberId": mail["numberId"]},
    )
    assert again.status_code == 409 and again.json()["error"]["code"] == "do_not_contact"


async def _whatsapp_number(admin_engine: AsyncEngine, owner: Account) -> str:
    async with admin_engine.begin() as db:
        source = await db.scalar(
            text(
                "INSERT INTO source_connections (tenant_id, name, description, kind, preset,"
                " field_mapping, public_key, status) VALUES (:t, 'WhatsApp', '', 'webhook',"
                " 'whatsapp', '{}', :k, 'connected') RETURNING id"
            ),
            {"t": owner.tenant_id, "k": f"wa-{owner.tenant_id}"},
        )
        await db.execute(
            text(
                "INSERT INTO whatsapp_connections (tenant_id, connection_id, waba_id,"
                " phone_number_id, display_phone, verified_name, access_token_encrypted,"
                " app_secret_encrypted, verify_token_hash, webhook_verified_at, provider, channel)"
                " VALUES (:t, :c, 'waba', 'pnid', '+919800000000', 'Shop', 'x', 'x', 'x', now(),"
                " 'meta', 'whatsapp')"
            ),
            {"t": owner.tenant_id, "c": source},
        )
    return str(source)


async def test_whatsapp_sends_the_pdf_in_the_window_or_needs_a_template(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    number = await _whatsapp_number(admin_engine, owner)
    deal_id = await _deal(client, owner.headers, "wa-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    path = f"/v1/quotes/{quote['id']}/send"
    closed = await client.post(
        path, headers=owner.headers, json={"channel": "whatsapp", "numberId": number}
    )
    assert closed.status_code == 422 and closed.json()["error"]["code"] == "template_required"

    async def templates(self: Any, account: Any, name: str | None = None) -> list[TemplateOut]:
        return [
            TemplateOut(
                name="quote_ready",
                language="en",
                body="Your quotation {{1}} is ready: {{2}}",
                parameterCount=2,
            )
        ]

    monkeypatch.setattr(type(providers.get("meta")), "templates", templates)
    monkeypatch.setattr(providers, "account_for", lambda row: None)
    template = {
        "channel": "whatsapp",
        "numberId": number,
        "templateName": "quote_ready",
        "language": "en",
        "parameters": [quote["number"], "LINK"],
    }
    no_opt_in = await client.post(path, headers=owner.headers, json=template)
    assert no_opt_in.status_code == 409
    assert no_opt_in.json()["error"]["code"] == "whatsapp_opt_in_required"
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE contacts SET whatsapp_opt_in = true"))
    by_template = await client.post(path, headers=owner.headers, json=template)
    assert by_template.status_code == 200, by_template.text

    # The customer wrote in the last day: the PDF goes as a document, the link in its caption.
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE whatsapp_conversations SET last_inbound_at = now()"))
    in_window = await client.post(
        path, headers=owner.headers, json={"channel": "whatsapp", "numberId": number}
    )
    assert in_window.status_code == 200, in_window.text
    async with admin_engine.connect() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT kind, payload, media_id, client_key FROM whatsapp_messages"
                    " WHERE direction = 'outbound' ORDER BY id"
                )
            )
        ).all()
    assert [r.kind for r in rows] == ["template", "document"]
    assert (
        rows[1].media_id is not None
        and in_window.json()["link"] in rows[1].payload["document"]["caption"]
    )
    assert rows[0].client_key != rows[1].client_key


async def test_resending_a_quote_whose_pdf_file_is_gone_attaches_the_pdf_that_was_sent(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    from janus_api.whatsapp.worker import run_once as send_once

    FakeSmtp.sent = []
    monkeypatch.setattr(email_provider, "_smtp", lambda account: FakeSmtp())
    owner = await signup(client, mailbox)
    h = owner.headers
    inbox = await client.post(
        "/v1/whatsapp/numbers/email",
        headers=h,
        json={
            "label": "Sales mail",
            "address": "sales@shop.example",
            "smtpHost": "smtp.example.com",
            "smtpPort": 587,
            "smtpUsername": "sales@shop.example",
            "smtpPassword": "app-password",
        },
    )
    assert inbox.status_code == 201, inbox.text
    deal_id = await _deal(client, h, "mail-lost", email="ravi@buyer.example")
    await _item(client, h, deal_id, hsn="9403")
    quote = await _quote(client, h, deal_id, sameState=True)
    path = f"/v1/quotes/{quote['id']}/send"
    mail = {"channel": "email", "numberId": inbox.json()["id"]}
    assert (await client.post(path, headers=h, json=mail)).status_code == 200
    assert await send_once(worker)
    sent = next(FakeSmtp.sent[0].iter_attachments()).get_content()
    async with admin_engine.connect() as db:
        dead = await db.scalar(text("SELECT pdf_key FROM crm_quote_versions"))
    await blobstore.delete(dead)

    async def resend(how: dict[str, str], lost: str) -> None:
        """Sends again with the file lost (key kept) or its key cleared (an erasure, a lost
        store): the attachment is the PDF that was sent, under a key that holds it."""
        if lost == "key":
            async with admin_engine.begin() as db:
                await db.execute(text("UPDATE crm_quote_versions SET pdf_key = NULL"))
        again = await client.post(path, headers=h, json=how)
        assert again.status_code == 200, (how, lost, again.text)
        async with admin_engine.connect() as db:
            row = (
                await db.execute(
                    text(
                        "SELECT m.kind, c.storage_key FROM whatsapp_messages m JOIN chat_media c"
                        " ON c.id = m.media_id ORDER BY m.id DESC LIMIT 1"
                    )
                )
            ).one()
        assert row.kind == how["channel"].replace("whatsapp", "document")
        assert row.storage_key != dead and await blobstore.get(row.storage_key) == sent

    for lost in ("file", "key"):
        await resend(mail, lost)
        assert await send_once(worker)
        assert next(FakeSmtp.sent[-1].iter_attachments()).get_content() == sent, lost

    # On WhatsApp inside the 24-hour window, the same PDF goes as a document.
    number = await _whatsapp_number(admin_engine, owner)
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE crm_quote_versions SET pdf_key = :k"), {"k": dead})
        await db.execute(
            text(
                "INSERT INTO whatsapp_conversations (tenant_id, connection_id, contact_id,"
                " last_inbound_at) SELECT tenant_id, :c, id, now() FROM contacts"
            ),
            {"c": int(number)},
        )
    for lost in ("file", "key"):
        await resend({"channel": "whatsapp", "numberId": number}, lost)


# ---------------------------------------------------------------------------------------------
# P0-6: discount approval
# ---------------------------------------------------------------------------------------------


async def test_a_discount_above_the_limit_needs_someone_else_to_approve(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    # The owner holds quotes:approve and sees every rep's deals; the rep owns the quote.
    manager = owner.headers
    settings = (await client.get("/v1/quotes/settings", headers=owner.headers)).json()
    fields = {
        k: v for k, v in settings.items() if k not in ("bankAccountMasked", "nextNumber", "canEdit")
    }
    assert (
        await client.put(
            "/v1/quotes/settings", headers=rep, json={**fields, "approvalAbovePct": "10"}
        )
    ).status_code == 403
    saved = await client.put(
        "/v1/quotes/settings", headers=owner.headers, json={**fields, "approvalAbovePct": "10"}
    )
    assert saved.status_code == 200, saved.text

    deal_id = await _deal(client, rep, "disc-1")
    await _item(client, rep, deal_id, hsn="9403", discountPct="15")
    quote = await _quote(client, rep, deal_id, sameState=True)
    assert quote["approval"]["state"] == "required" and quote["maxDiscountPct"] == "15.00"
    assert "request_approval" in quote["allowedActions"]
    blocked = await client.post(
        f"/v1/quotes/{quote['id']}/send", headers=rep, json={"channel": "manual"}
    )
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "approval_needed"
    asked = await client.post(
        f"/v1/quotes/{quote['id']}/request-approval", headers=rep, json={"note": "Big order"}
    )
    assert asked.status_code == 200 and asked.json()["approval"]["state"] == "pending"
    # A rep cannot approve, and an approver cannot approve their own quote.
    assert (
        await client.post(f"/v1/quotes/{quote['id']}/approve", headers=rep, json={})
    ).status_code == 403
    waiting = (await client.get("/v1/quotes?awaiting=my_approval", headers=manager)).json()
    assert [q["id"] for q in waiting["items"]] == [quote["id"]]
    approved = await client.post(f"/v1/quotes/{quote['id']}/approve", headers=manager, json={})
    assert approved.status_code == 200, approved.text
    q = approved.json()
    assert q["approval"]["state"] == "approved" and q["blockers"] == []

    # Changing the price after approval asks again.
    changed = await client.put(
        f"/v1/quotes/{quote['id']}",
        headers=rep,
        json=_edit(q, lines=[{**_edit(q)["lines"][0], "discountValue": "20"}]),
    )
    assert changed.json()["approval"]["state"] == "required"
    back = await client.put(
        f"/v1/quotes/{quote['id']}",
        headers=rep,
        json=_edit(changed.json(), lines=_edit(q)["lines"]),
    )
    # Approval is for exact prices: even changing them back needs a fresh approval.
    assert back.json()["approval"]["state"] == "required"
    await client.post(f"/v1/quotes/{quote['id']}/request-approval", headers=rep, json={})
    again = await client.post(f"/v1/quotes/{quote['id']}/approve", headers=manager, json={})
    assert again.json()["approval"]["state"] == "approved"
    sent = await client.post(
        f"/v1/quotes/{quote['id']}/send", headers=rep, json={"channel": "manual"}
    )
    assert sent.status_code == 200, sent.text

    # The owner of a quote never approves it, even with quotes:approve.
    own_deal = await _deal(client, owner.headers, "disc-2")
    await _item(client, owner.headers, own_deal, hsn="9403", discountPct="15")
    own = await _quote(client, owner.headers, own_deal, sameState=True)
    await client.post(f"/v1/quotes/{own['id']}/request-approval", headers=owner.headers, json={})
    self_approved = await client.post(
        f"/v1/quotes/{own['id']}/approve", headers=owner.headers, json={}
    )
    assert (
        self_approved.status_code == 403
        and self_approved.json()["error"]["code"] == "self_approval"
    )


# ---------------------------------------------------------------------------------------------
# P0-7: the customer's link
# ---------------------------------------------------------------------------------------------


async def test_the_customer_accepts_on_the_link_with_evidence(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner.headers, "link-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    token = await _send_manual(client, owner.headers, quote["id"])
    async with admin_engine.connect() as db:
        stored = await db.scalar(text("SELECT public_token_hash FROM crm_quotes"))
        found = await db.scalar(
            text("SELECT count(*) FROM crm_quotes WHERE row_to_json(crm_quotes)::text LIKE :t"),
            {"t": f"%{token}%"},
        )
    assert stored and stored != token and found == 0

    base = f"/v1/public/quotes/{token}"
    # The seller checking their own link, signed in, is not the customer opening it.
    own = await client.get(base, headers=owner.headers)
    assert own.status_code == 200, own.text
    unseen = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    assert unseen["viewCount"] == 0 and unseen["firstViewedAt"] is None
    first = await client.get(base)
    assert first.status_code == 200, first.text
    view = first.json()
    assert (
        view["canRespond"]
        and view["version"] == 1
        and view["document"]["number"] == quote["number"]
    )
    assert "id" not in view and "dealId" not in view
    await client.get(base)  # the same browser within 30 minutes counts once
    shown = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    assert shown["viewCount"] == 1 and shown["firstViewedAt"]
    assert (await client.get(f"{base}/pdf")).content.startswith(b"%PDF")

    stale = await client.post(
        f"{base}/accept", json={"name": "Ravi Kumar", "agree": True, "version": 2}
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "quote_revised"
    accepted = await client.post(
        f"{base}/accept",
        json={"name": "Ravi Kumar", "contact": "ravi@buyer.example", "agree": True, "version": 1},
    )
    assert accepted.status_code == 200, accepted.text
    assert (
        accepted.json()["status"] == "accepted" and accepted.json()["respondedBy"] == "Ravi Kumar"
    )
    twice = await client.post(
        f"{base}/accept", json={"name": "Ravi Kumar", "agree": True, "version": 1}
    )
    assert twice.status_code == 409 and twice.json()["error"]["code"] == "already_accepted"

    q = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    assert (q["status"], q["acceptedVia"], q["acceptedByName"], q["acceptanceIp"]) == (
        "accepted",
        "link",
        "Ravi Kumar",
        "127.0.0.1",
    )
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    assert deal["stage"] == "won" and deal["amount"] == q["taxable"]
    async with admin_engine.connect() as db:
        evidence = (
            await db.execute(
                text(
                    "SELECT q.accepted_doc_sha256, v.sha256, e.user_agent, e.actor_label"
                    " FROM crm_quotes q JOIN crm_quote_versions v ON v.quote_id = q.id"
                    " JOIN crm_quote_events e ON e.quote_id = q.id AND e.kind = 'accepted'"
                )
            )
        ).one()
    assert evidence[0] == evidence[1] and evidence[2] == "Janus tests"
    assert evidence[3] == "Customer: Ravi Kumar"
    # The audit log names the customer for what they did on the link, not the deal's owner.
    trail = (
        await client.get("/v1/audit/events?area=sales&limit=20", headers=owner.headers)
    ).json()["events"]
    theirs = {e["action"]: e for e in trail if e["who"] == "Customer: Ravi Kumar"}
    assert {"quote.status_changed", "deal.won", "deal.stage_changed"} <= set(theirs)
    assert all(e["whoId"] is None for e in theirs.values())
    accepted_row = {"label": "Status", "value": "accepted"}
    assert accepted_row in theirs["quote.status_changed"]["details"]
    mine = (
        await client.get(
            f"/v1/audit/events?person={owner.user_id}&limit=100", headers=owner.headers
        )
    ).json()["events"]
    assert "deal.won" not in {e["action"] for e in mine}
    assert not [
        e for e in mine if e["action"] == "quote.status_changed" and accepted_row in e["details"]
    ]
    history = (await client.get(f"/v1/deals/{deal_id}/events", headers=owner.headers)).json()
    won = next(e for e in history if e["action"] == "deal.won")
    assert (won["userId"], won["userName"]) == (None, "Customer: Ravi Kumar")

    assert (await client.get("/v1/public/quotes/" + "x" * 43)).status_code == 404


async def test_decline_cancel_and_rate_limit_on_the_link(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner.headers, "link-2")
    await _item(client, owner.headers, deal_id, hsn="9403")
    one = await _quote(client, owner.headers, deal_id, sameState=True)
    two = await _quote(client, owner.headers, deal_id, sameState=True)
    first, second = (
        await _send_manual(client, owner.headers, one["id"]),
        await _send_manual(client, owner.headers, two["id"]),
    )
    declined = await client.post(
        f"/v1/public/quotes/{first}/decline", json={"reason": "Price is too high", "version": 1}
    )
    assert declined.status_code == 200 and declined.json()["status"] == "rejected"
    q = (await client.get(f"/v1/quotes/{one['id']}", headers=owner.headers)).json()
    assert q["status"] == "rejected" and q["declineReason"] == "Price is too high"
    trail = (
        await client.get("/v1/audit/events?area=sales&limit=20", headers=owner.headers)
    ).json()["events"]
    said_no = next(e for e in trail if e["action"] == "quote.status_changed")
    assert (said_no["who"], said_no["whoId"]) == ("Customer", None)

    cancel = await client.post(
        f"/v1/quotes/{two['id']}/cancel", headers=owner.headers, json={"reason": "Wrong items"}
    )
    assert cancel.status_code == 200
    assert (await client.get(f"/v1/public/quotes/{second}")).status_code == 404

    for _ in range(30):
        assert (await client.get(f"/v1/public/quotes/{first}")).status_code == 200
    assert (await client.get(f"/v1/public/quotes/{first}")).status_code == 429


# ---------------------------------------------------------------------------------------------
# P0-8 and P1: expiry and reminders, run by the worker's own login
# ---------------------------------------------------------------------------------------------


async def test_the_worker_expires_sent_quotes_past_validity(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner.headers, "exp-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    sent = await _quote(client, owner.headers, deal_id, sameState=True)
    token = await _send_manual(client, owner.headers, sent["id"])
    draft = await _quote(client, owner.headers, deal_id, sameState=True)
    fresh = await _quote(client, owner.headers, deal_id, sameState=True)
    await _send_manual(client, owner.headers, fresh["id"])
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_quotes SET valid_until = :d WHERE id IN (:a, :b)"),
            {"d": ist_today() - timedelta(days=1), "a": int(sent["id"]), "b": int(draft["id"])},
        )
    assert await expire_once(worker)
    assert not await expire_once(worker)
    statuses = {
        q["id"]: q["status"]
        for q in (await client.get(f"/v1/quotes?deal_id={deal_id}", headers=owner.headers)).json()[
            "items"
        ]
    }
    assert statuses == {sent["id"]: "expired", draft["id"]: "draft", fresh["id"]: "sent"}
    public = (await client.get(f"/v1/public/quotes/{token}")).json()
    assert public["expired"] is True and public["canRespond"] is False


async def test_reminders_go_before_expiry_by_the_same_channel(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    monkeypatch.setattr(email_provider, "_smtp", lambda account: FakeSmtp())
    owner = await signup(client, mailbox)
    inbox = await client.post(
        "/v1/whatsapp/numbers/email",
        headers=owner.headers,
        json={
            "label": "Sales mail",
            "address": "sales@shop.example",
            "fromName": "Shop Sales",
            "smtpHost": "smtp.example.com",
            "smtpPort": 587,
            "smtpUsername": "sales@shop.example",
            "smtpPassword": "app-password",
        },
    )
    assert inbox.status_code == 201, inbox.text
    deal_id = await _deal(client, owner.headers, "rem-1", email="ravi@buyer.example")
    await _item(client, owner.headers, deal_id, hsn="9403")
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    sent = await client.post(
        f"/v1/quotes/{quote['id']}/send",
        headers=owner.headers,
        json={"channel": "email", "numberId": inbox.json()["id"]},
    )
    assert sent.status_code == 200, sent.text
    assert not await remind_once(worker)  # not close to expiry yet
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_quotes SET valid_until = :d, sent_at = now() - interval '2 days'"),
            {"d": ist_today() + timedelta(days=2)},
        )
    assert await remind_once(worker)
    assert not await remind_once(worker)  # at most one a day
    async with admin_engine.connect() as db:
        subjects = (
            await db.scalars(
                text("SELECT subject FROM whatsapp_messages WHERE kind = 'email' ORDER BY id")
            )
        ).all()
    assert subjects[-1] == f"Reminder: quotation {quote['number']}"
    q = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    assert q["remindersSent"] == 1
    paused = await client.patch(
        f"/v1/quotes/{quote['id']}/reminders", headers=owner.headers, json={"paused": True}
    )
    assert paused.json()["remindersPaused"] is True
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE crm_quotes SET last_reminder_at = now() - interval '2 days'"))
    assert not await remind_once(worker)


async def test_a_reminder_that_cannot_go_is_said_once_not_every_day(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    monkeypatch.setattr(email_provider, "_smtp", lambda account: FakeSmtp())
    owner = await signup(client, mailbox)
    inbox = await client.post(
        "/v1/whatsapp/numbers/email",
        headers=owner.headers,
        json={
            "label": "Sales mail",
            "address": "sales@shop.example",
            "fromName": "Shop Sales",
            "smtpHost": "smtp.example.com",
            "smtpPort": 587,
            "smtpUsername": "sales@shop.example",
            "smtpPassword": "app-password",
        },
    )
    deal_id = await _deal(client, owner.headers, "rem-2", email="ravi@buyer.example")
    await _item(client, owner.headers, deal_id, hsn="9403")
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    sent = await client.post(
        f"/v1/quotes/{quote['id']}/send",
        headers=owner.headers,
        json={"channel": "email", "numberId": inbox.json()["id"]},
    )
    assert sent.status_code == 200, sent.text
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE contacts SET do_not_contact = true"))
        await db.execute(
            text("UPDATE crm_quotes SET valid_until = :d, sent_at = now() - interval '2 days'"),
            {"d": ist_today() + timedelta(days=3)},
        )
    for _day in range(3):
        assert await remind_once(worker)
        async with admin_engine.begin() as db:  # a day passes
            await db.execute(
                text("UPDATE crm_quotes SET last_reminder_at = now() - interval '25 hours'")
            )
    async with admin_engine.connect() as db:
        skipped = await db.scalar(
            text("SELECT count(*) FROM crm_quote_events WHERE kind = 'reminder_skipped'")
        )
    assert skipped == 1
    q = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    assert q["remindersSent"] == 0


# ---------------------------------------------------------------------------------------------
# P0-9 and scope: lists, search, summary, duplicate, another rep's quotes
# ---------------------------------------------------------------------------------------------


async def test_list_search_summary_and_duplicate(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    first = await _deal(client, owner.headers, "list-1", company="Sharma Steels")
    second = await _deal(client, owner.headers, "list-2", company="Gupta Foods")
    for deal_id in (first, second):
        await _item(client, owner.headers, deal_id, hsn="9403")
    a = await _quote(client, owner.headers, first, sameState=True)
    copy = await client.post(f"/v1/quotes/{a['id']}/duplicate", headers=owner.headers)
    assert copy.status_code == 201 and copy.json()["number"] == f"{SERIES}/0002"
    assert copy.json()["total"] == a["total"]
    b = await _quote(client, owner.headers, second, sameState=True)
    found = (await client.get("/v1/quotes?q=sharma", headers=owner.headers)).json()
    assert found["total"] == 2 and {q["dealId"] for q in found["items"]} == {first}
    page = (await client.get("/v1/quotes?limit=2", headers=owner.headers)).json()
    assert page["total"] == 3 and page["nextCursor"] == "2"
    summary = (await client.get("/v1/quotes/summary", headers=owner.headers)).json()
    # Drafts are not offers yet: nothing has gone to a customer.
    assert summary["openCount"] == 0
    for quote_id in (copy.json()["id"], b["id"]):
        await _send_manual(client, owner.headers, quote_id)
    summary = (await client.get("/v1/quotes/summary", headers=owner.headers)).json()
    # Three quotes on two deals, the latest of each sent: two open offers, each 2360.00.
    assert summary["openCount"] == 2 and summary["openValue"] == "4720.00"


async def test_accepting_one_quote_closes_the_deals_other_offers(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner.headers, "siblings-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    a = await _quote(client, owner.headers, deal_id, sameState=True)
    b = (await client.post(f"/v1/quotes/{a['id']}/duplicate", headers=owner.headers)).json()
    # A discount on the quote: the deal's value becomes the quote's, which the deal says.
    discounted = await client.put(
        f"/v1/quotes/{b['id']}", headers=owner.headers, json=_edit(b, quoteDiscount="200.00")
    )
    assert discounted.status_code == 200, discounted.text
    for quote_id in (a["id"], b["id"]):
        await _send_manual(client, owner.headers, quote_id)
    accepted = await _accept(client, owner.headers, b["id"])
    assert accepted.status_code == 200, accepted.text
    other = (await client.get(f"/v1/quotes/{a['id']}", headers=owner.headers)).json()
    assert other["status"] == "cancelled"
    assert other["cancelReason"] == f"Quote {b['number']} on this deal was accepted."
    summary = (await client.get("/v1/quotes/summary", headers=owner.headers)).json()
    assert summary["openCount"] == 0
    # The deal's timeline says its value now comes from the accepted quote.
    events = (await client.get(f"/v1/deals/{deal_id}/events", headers=owner.headers)).json()
    assert any(e["details"].get("amount_from_quote") == b["number"] for e in events)


async def test_a_quote_made_on_a_reps_deal_belongs_to_the_rep(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    deal_id = await _deal(client, rep, "rep-deal-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    assert quote["ownerId"] is not None and quote["ownerId"] == deal["ownerId"]
    assert (await client.get(f"/v1/quotes/{quote['id']}", headers=rep)).status_code == 200


async def test_a_rep_cannot_reach_another_reps_quotes(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    deal_id = await _deal(client, owner.headers, "scope-1")
    await _item(client, owner.headers, deal_id, hsn="9403")
    quote = await _quote(client, owner.headers, deal_id, sameState=True)
    q = quote["id"]
    assert (await client.get("/v1/quotes", headers=rep)).json()["total"] == 0
    for method, path, body in (
        ("GET", f"/v1/quotes/{q}", None),
        ("PUT", f"/v1/quotes/{q}", _edit(quote)),
        ("PATCH", f"/v1/quotes/{q}", {"status": "accepted", "note": "yes please"}),
        ("POST", f"/v1/quotes/{q}/revise", {}),
        ("POST", f"/v1/quotes/{q}/duplicate", None),
        ("POST", f"/v1/quotes/{q}/send", {"channel": "manual"}),
        ("GET", f"/v1/quotes/{q}/send-options", None),
        ("GET", f"/v1/quotes/{q}/versions", None),
        ("GET", f"/v1/quotes/{q}/events", None),
        ("GET", f"/v1/quotes/{q}/document", None),
        ("GET", f"/v1/quotes/{q}/pdf", None),
        ("POST", f"/v1/quotes/{q}/cancel", {"reason": "not mine"}),
        ("POST", f"/v1/deals/{deal_id}/quote", {"sameState": True}),
    ):
        response = await client.request(method, path, headers=rep, json=body)
        assert response.status_code == 404, (method, path, response.status_code)


# ---------------------------------------------------------------------------------------------
# A deal won or lost on its own, with its quote still open
# ---------------------------------------------------------------------------------------------


async def _move(
    client: httpx.AsyncClient, who: dict[str, str], deal_id: str, stage: str, **more: Any
) -> httpx.Response:
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=who)).json()
    body = {"name": deal["name"], "amount": deal["amount"], "version": deal["version"]}
    return await client.put(
        f"/v1/deals/{deal_id}", headers=who, json={**body, "stage": stage, **more}
    )


async def test_a_won_deals_open_quote_can_be_answered_and_finance_has_the_deal(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    who = owner.headers
    deal_id = await _deal(client, who, "won-open-quote")
    await _item(client, who, deal_id, hsn="9403")
    quote = await _quote(client, who, deal_id, sameState=True)
    await _send_manual(client, who, quote["id"])
    assert (await _move(client, who, deal_id, "won")).status_code == 200

    shown = (await client.get(f"/v1/quotes/{quote['id']}", headers=who)).json()
    assert shown["status"] == "sent"
    assert {"accept", "decline", "cancel"} <= set(shown["allowedActions"])
    assert not {"send", "edit", "revise"} & set(shown["allowedActions"])

    # Finance off: nobody is said to have been told. On: the deal waits in its list.
    billing = (await client.get(f"/v1/deals/{deal_id}/billing", headers=who)).json()
    assert billing == {"financeOn": False, "invoiceNumber": None, "waiting": False}
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO business_workspaces (tenant_id, workspace_type, name, status,"
                " created_by) VALUES (:t, 'finance_accounting', 'Finance', 'active', :u)"
            ),
            {"t": owner.tenant_id, "u": owner.user_id},
        )
    billing = (await client.get(f"/v1/deals/{deal_id}/billing", headers=who)).json()
    assert billing == {"financeOn": True, "invoiceNumber": None, "waiting": True}
    waiting = (await client.get("/v1/finance/deals", headers=who)).json()
    assert [d["id"] for d in waiting] == [deal_id]

    # The validity date passing since the win does not undo the customer's yes.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_quotes SET valid_until = CURRENT_DATE - 3 WHERE id = :q"),
            {"q": int(quote["id"])},
        )
    accepted = await _accept(client, who, quote["id"])
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"
    summary = (await client.get("/v1/quotes/summary", headers=who)).json()
    assert summary["openCount"] == 0 and summary["acceptedThisMonthCount"] == 1
    today = date.today().isoformat()
    invoice = await client.post(
        f"/v1/finance/invoices/from-quote/{quote['id']}",
        headers=who,
        json={"invoice_date": today, "due_date": today},
    )
    assert invoice.status_code == 201, invoice.text
    billing = (await client.get(f"/v1/deals/{deal_id}/billing", headers=who)).json()
    assert billing["invoiceNumber"] == invoice.json()["number"] and not billing["waiting"]


async def test_a_lost_deals_quote_can_be_declined_but_not_accepted(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    who = owner.headers
    deal_id = await _deal(client, who, "lost-open-quote")
    await _item(client, who, deal_id, hsn="9403")
    quote = await _quote(client, who, deal_id, sameState=True)
    await _send_manual(client, who, quote["id"])
    lost = await _move(client, who, deal_id, "lost", lostCategory="price", lostReason="Too costly")
    assert lost.status_code == 200, lost.text
    shown = (await client.get(f"/v1/quotes/{quote['id']}", headers=who)).json()
    assert "accept" not in shown["allowedActions"] and "decline" in shown["allowedActions"]
    refused = await _accept(client, who, quote["id"])
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "deal_lost"
    declined = await client.patch(
        f"/v1/quotes/{quote['id']}", headers=who, json={"status": "rejected", "note": "Too costly"}
    )
    assert declined.status_code == 200 and declined.json()["status"] == "rejected"
