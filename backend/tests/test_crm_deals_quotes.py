"""Phase 2, deals and quotes: items guarded and versioned, GST on quotes, status rules, one invoice
per accepted quote, owner change and credit splits (docs/plans/crm-sales-readiness.md)."""

from datetime import date
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.crm.quotes import fy_label, today
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

MAHARASHTRA = "27AAPFU0939F1ZV"
KARNATAKA = "29AAPFU0939F1ZR"
SERIES = f"QT/{fy_label(today())}"
YES = {"status": "accepted", "note": "Said yes on WhatsApp"}


async def _deal(client: httpx.AsyncClient, owner: Account, key: str, company: str = "") -> str:
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": key},
        json={
            "name": f"Buyer {key}",
            "phone": f"9000{abs(hash(key)) % 1000000:06d}",
            "company": company,
        },
    )
    assert lead.status_code in (200, 201), lead.text
    deal = await client.post(
        f"/v1/leads/{lead.json()['id']}/deal",
        headers=owner.headers,
        json={"name": f"Order {key}", "amount": "0", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    return str(deal.json()["id"])


async def _items(client: httpx.AsyncClient, headers: dict[str, str], deal_id: str) -> None:
    for item in (
        {
            "description": "Steel racks",
            "quantity": "2",
            "unitPrice": "1000.00",
            "discountPct": "10",
            "hsn": "9403",
            "gstRate": 18,
        },
        {
            "description": "Delivery",
            "quantity": "1",
            "unitPrice": "10.20",
            "hsn": "996511",
            "gstRate": 5,
        },
    ):
        made = await client.post(f"/v1/deals/{deal_id}/items", headers=headers, json=item)
        assert made.status_code == 201, made.text


async def _seller_gstin(admin_engine: AsyncEngine, owner: Account, gstin: str) -> None:
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO compliance_profiles (tenant_id, gstin, gst_filing, tds, pf_esi,"
                " company, updated_by) VALUES (:t, :g, 'monthly', false, false, true, :u)"
            ),
            {"t": owner.tenant_id, "g": gstin, "u": owner.user_id},
        )


async def _buyer_gstin(client: httpx.AsyncClient, owner: Account, gstin: str) -> None:
    account = (await client.get("/v1/accounts", headers=owner.headers)).json()[0]
    saved = await client.patch(
        f"/v1/accounts/{account['id']}", headers=owner.headers, json={"gstin": gstin}
    )
    assert saved.status_code == 200, saved.text


async def test_items_follow_the_deal_and_are_fixed_once_it_closes(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    deal_id = await _deal(client, owner, "items-1")
    await _items(client, owner.headers, deal_id)

    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    # 2 x 1000 less 10% plus 1 x 10.20: the value before GST.
    assert deal["amount"] == "1810.20"
    assert deal["version"] == 3

    # Someone who cannot see the deal cannot see or change its items.
    assert (await client.get(f"/v1/deals/{deal_id}/items", headers=rep)).status_code == 404
    sneaky = await client.post(
        f"/v1/deals/{deal_id}/items", headers=rep, json={"description": "x", "unitPrice": "1"}
    )
    assert sneaky.status_code == 404

    # With items, the value comes from them.
    typed = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={"name": deal["name"], "amount": "5000", "stage": "new", "version": deal["version"]},
    )
    assert typed.status_code == 422 and typed.json()["error"]["code"] == "amount_from_items"

    history = (await client.get(f"/v1/deals/{deal_id}/events", headers=owner.headers)).json()
    assert any(e["action"] == "deal.amount_changed" for e in history)

    won = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={
            "name": deal["name"],
            "amount": deal["amount"],
            "stage": "won",
            "version": deal["version"],
        },
    )
    assert won.status_code == 200, won.text
    item_id = (await client.get(f"/v1/deals/{deal_id}/items", headers=owner.headers)).json()[0][
        "id"
    ]
    closed = await client.put(
        f"/v1/deals/{deal_id}/items/{item_id}", headers=owner.headers, json={"quantity": "5"}
    )
    assert closed.status_code == 409 and closed.json()["error"]["code"] == "deal_closed"


async def test_quote_gst_within_and_across_states(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner, "gst-1", company="Acme Traders")
    await _items(client, owner.headers, deal_id)

    # Nothing known about either side's state: a person must say which.
    unknown = await client.post(f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={})
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "place_of_supply_needed"

    await _seller_gstin(admin_engine, owner, MAHARASHTRA)
    await _buyer_gstin(client, owner, MAHARASHTRA)
    setup = (await client.get(f"/v1/deals/{deal_id}/quote-setup", headers=owner.headers)).json()
    assert setup["sameState"] is True and setup["sellerState"] == "Maharashtra"

    within = await client.post(f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={})
    assert within.status_code == 201, within.text
    q = within.json()
    # Taxable 1810.20. CGST and SGST are each half the rate on every line, so always equal:
    # 162.00 + 0.255 -> 0.26 each, 324.52 in all (one paisa more than tax worked out in one go).
    assert (q["taxable"], q["igst"], q["total"]) == ("1810.20", "0.00", "2134.72")
    assert q["cgst"] == q["sgst"] == "162.26"
    assert q["number"] == f"{SERIES}/0001"
    assert [i["hsn"] for i in q["items"]] == ["9403", "996511"]

    await _buyer_gstin(client, owner, KARNATAKA)
    across = (
        await client.post(f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={})
    ).json()
    assert (across["cgst"], across["sgst"], across["igst"]) == ("0.00", "0.00", "324.51")
    assert across["number"] == f"{SERIES}/0002"


async def test_quote_status_rules_and_accepting_wins_the_deal(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner, "status-1")
    await _items(client, owner.headers, deal_id)
    first = (
        await client.post(
            f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": False}
        )
    ).json()
    second = (
        await client.post(
            f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": False}
        )
    ).json()

    path = f"/v1/quotes/{first['id']}"
    assert (await client.patch(path, headers=owner.headers, json={"status": "sent"})).json()[
        "sentAt"
    ]
    unsaid = await client.patch(path, headers=owner.headers, json={"status": "rejected"})
    assert unsaid.status_code == 422 and unsaid.json()["error"]["code"] == "note_required"
    rejected = await client.patch(
        path, headers=owner.headers, json={"status": "rejected", "note": "Went with another"}
    )
    assert rejected.status_code == 200
    back = await client.patch(path, headers=owner.headers, json=YES)
    assert back.status_code == 409 and back.json()["error"]["code"] == "invalid_quote_status"

    accepted = await client.patch(f"/v1/quotes/{second['id']}", headers=owner.headers, json=YES)
    assert accepted.status_code == 200, accepted.text
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    assert deal["stage"] == "won" and deal["amount"] == "1810.20" and deal["wonAt"]

    # Revising the rejected quote is refused now the deal is won.
    revised = await client.post(f"{path}/revise", headers=owner.headers, json={})
    assert revised.status_code == 409


async def test_revising_takes_the_current_items(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner, "revise-1")
    await _items(client, owner.headers, deal_id)
    quote = (
        await client.post(
            f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": True}
        )
    ).json()
    await client.post(
        f"/v1/deals/{deal_id}/items",
        headers=owner.headers,
        json={"description": "Installation", "unitPrice": "500", "hsn": "998719", "gstRate": 18},
    )
    # A draft is edited on the quote itself; only a sent (declined, expired) one is revised.
    draft = await client.post(f"/v1/quotes/{quote['id']}/revise", headers=owner.headers, json={})
    assert draft.status_code == 409
    sent = await client.patch(
        f"/v1/quotes/{quote['id']}", headers=owner.headers, json={"status": "sent"}
    )
    assert sent.status_code == 200, sent.text
    revised = await client.post(f"/v1/quotes/{quote['id']}/revise", headers=owner.headers, json={})
    assert revised.status_code == 201, revised.text
    body = revised.json()
    # The new version keeps what was sent; it takes the deal's current pricing when asked.
    assert body["version"] == 2 and len(body["items"]) == 2 and body["status"] == "draft"
    refreshed = await client.post(f"/v1/quotes/{quote['id']}/refresh", headers=owner.headers)
    assert refreshed.status_code == 200, refreshed.text
    assert len(refreshed.json()["items"]) == 3 and refreshed.json()["taxable"] == "2310.20"
    versions = (
        await client.get(f"/v1/quotes/{quote['id']}/versions", headers=owner.headers)
    ).json()
    assert versions[0]["version"] == 1 and versions[0]["snapshot"]["taxable"] == "1810.20"


async def test_an_accepted_quote_becomes_one_invoice_with_the_same_figures(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner, "invoice-1")
    await _items(client, owner.headers, deal_id)
    quote = (
        await client.post(
            f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": True}
        )
    ).json()
    today = date.today().isoformat()
    body = {"invoice_date": today, "due_date": today}
    early = await client.post(
        f"/v1/finance/invoices/from-quote/{quote['id']}", headers=owner.headers, json=body
    )
    assert early.status_code == 409

    await client.patch(f"/v1/quotes/{quote['id']}", headers=owner.headers, json=YES)
    made = await client.post(
        f"/v1/finance/invoices/from-quote/{quote['id']}", headers=owner.headers, json=body
    )
    assert made.status_code == 201, made.text
    invoice = made.json()
    assert invoice["total_paise"] == 213472 and invoice["taxable_paise"] == 181020
    assert invoice["cgst_paise"] == invoice["sgst_paise"] == 16226
    assert invoice["total_paise"] == int(quote["total"].replace(".", ""))
    assert invoice["deal_ref"] == deal_id
    assert [line["hsn"] for line in invoice["lines"]] == ["9403", "996511"]

    again = await client.post(
        f"/v1/finance/invoices/from-quote/{quote['id']}", headers=owner.headers, json=body
    )
    assert again.status_code == 200 and again.json()["id"] == invoice["id"]
    shown = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    assert shown["invoiceNumber"] == invoice["number"]


async def test_a_quote_whose_deal_is_invoiced_is_not_invoiced_again(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner, "invoice-2")
    await _items(client, owner.headers, deal_id)
    quote = (
        await client.post(
            f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": True}
        )
    ).json()
    await client.patch(f"/v1/quotes/{quote['id']}", headers=owner.headers, json=YES)
    today = date.today().isoformat()
    from_deal = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, "Idempotency-Key": "deal-invoice-2"},
        json={
            "customer": "Buyer invoice-2",
            "customer_company": "",
            "deal_ref": deal_id,
            "invoice_date": today,
            "due_date": today,
            "same_state": True,
            "lines": [
                {
                    "item": "Steel racks",
                    "hsn": "9403",
                    "qty": 2,
                    "rate_paise": 90000,
                    "gst_rate": 18,
                }
            ],
        },
    )
    assert from_deal.status_code == 201, from_deal.text
    number = from_deal.json()["number"]

    shown = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
    assert shown["invoiceNumber"] == number and "invoice" not in shown["allowedActions"]
    again = await client.post(
        f"/v1/finance/invoices/from-quote/{quote['id']}",
        headers=owner.headers,
        json={"invoice_date": today, "due_date": today},
    )
    assert again.status_code == 409 and number in again.json()["error"]["message"]
    invoices = (
        await client.get(f"/v1/finance/invoices?deals={deal_id}", headers=owner.headers)
    ).json()
    assert [row["number"] for row in invoices] == [number]


async def test_finance_bills_a_won_deal_without_crm_access(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    won_id = await _deal(client, owner, "billable-1")
    await _items(client, owner.headers, won_id)
    quote = (
        await client.post(
            f"/v1/deals/{won_id}/quote", headers=owner.headers, json={"sameState": True}
        )
    ).json()
    await client.patch(f"/v1/quotes/{quote['id']}", headers=owner.headers, json=YES)
    open_id = await _deal(client, owner, "billable-2")
    finance = await accept_new(
        client, await invite(client, mailbox, owner, "fm@example.com", "finance_manager")
    )
    assert (await client.get("/v1/deals", headers=finance)).status_code == 403

    offered = (await client.get("/v1/finance/deals", headers=finance)).json()
    assert [d["id"] for d in offered] == [won_id]
    assert offered[0]["customerState"] is None
    deal = next(
        d
        for d in (await client.get("/v1/deals", headers=owner.headers)).json()
        if d["id"] == won_id
    )
    placed = await client.patch(
        f"/v1/contacts/{deal['customerId']}",
        headers=owner.headers,
        json={"placeOfSupply": "Karnataka"},
    )
    assert placed.status_code == 200, placed.text
    offered = (await client.get("/v1/finance/deals", headers=finance)).json()
    assert offered[0]["customerState"] == "Karnataka"
    assert [(i["hsn"], i["lineTotal"]) for i in offered[0]["items"]] == [
        ("9403", "1800.00"),
        ("996511", "10.20"),
    ]
    assert (await client.get("/v1/finance/deals?q=nobody", headers=finance)).json() == []

    today = date.today().isoformat()
    made = await client.post(
        f"/v1/finance/invoices/from-quote/{quote['id']}",
        headers=finance,
        json={"invoice_date": today, "due_date": today},
    )
    assert made.status_code == 201, made.text
    assert (await client.get("/v1/finance/deals", headers=finance)).json() == []
    again = (await client.get(f"/v1/finance/deals?deal={won_id}", headers=finance)).json()
    assert [d["id"] for d in again] == [won_id]
    assert (await client.get(f"/v1/finance/deals?deal={open_id}", headers=finance)).json() == []


async def test_a_deal_is_invoiced_while_an_invoice_still_bills_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """One meaning of "invoiced" on the quote, the uninvoiced deals, Finance's deal picker and the
    Advisor: an invoice bills its deal until approved credit notes cover all of it."""
    owner = await signup(client, mailbox)
    second = await accept_new(
        client, await invite(client, mailbox, owner, "second@example.com", role="owner")
    )
    deal_id = await _deal(client, owner, "credited-1")
    await _items(client, owner.headers, deal_id)
    quote = (
        await client.post(
            f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": True}
        )
    ).json()
    await client.patch(f"/v1/quotes/{quote['id']}", headers=owner.headers, json=YES)
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
    won = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={**{k: deal[k] for k in ("name", "amount", "version")}, "stage": "won"},
    )
    assert won.status_code == 200, won.text

    async def to_bill() -> dict[str, object]:
        shown = (await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)).json()
        picker = (await client.get("/v1/finance/deals", headers=owner.headers)).json()
        listed = (await client.get("/v1/deals?uninvoiced=true", headers=owner.headers)).json()
        # What the New invoice dialog calls "invoiced" and asks to confirm before billing again.
        billing = (
            await client.get(f"/v1/finance/invoices?deals={deal_id}", headers=owner.headers)
        ).json()
        assert bool(billing) is (not picker)
        advice = (await client.get("/v1/business/advisor", headers=owner.headers)).json()
        return {
            "quote": (shown["invoiceNumber"], "invoice" in shown["allowedActions"]),
            "picker": [d["id"] for d in picker],
            "uninvoiced": [d["id"] for d in listed],
            "advisor": any(f["id"] == "won-not-invoiced" for f in advice["findings"]),
        }

    def unbilled(invoice: str | None) -> dict[str, object]:
        return {
            "quote": (invoice, invoice is None),
            "picker": [deal_id],
            "uninvoiced": [deal_id],
            "advisor": True,
        }

    billed = {"picker": [], "uninvoiced": [], "advisor": False}
    assert await to_bill() == unbilled(None)

    today = date.today().isoformat()
    invoice = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, "Idempotency-Key": "credited-invoice-1"},
        json={
            "customer": "Buyer credited-1",
            "customer_company": "",
            "deal_ref": deal_id,
            "invoice_date": today,
            "due_date": today,
            "same_state": True,
            "lines": [
                {
                    "item": "Steel racks",
                    "hsn": "9403",
                    "qty": 2,
                    "rate_paise": 90000,
                    "gst_rate": 18,
                }
            ],
        },
    )
    assert invoice.status_code == 201, invoice.text
    number, total = invoice.json()["number"], invoice.json()["total_paise"]
    assert await to_bill() == {**billed, "quote": (number, False)}

    async def credit(invoice_id: str, paise: int, key: str) -> None:
        raised = await client.post(
            f"/v1/finance/invoices/{invoice_id}/credit-notes",
            headers={**owner.headers, "Idempotency-Key": key},
            json={
                "amount_paise": paise,
                "kind": "credit",
                "reason": "Order cut",
                "noted_on": today,
            },
        )
        assert raised.status_code == 201, raised.text
        [note] = [n["id"] for n in raised.json()["credit_notes"] if n["status"] == "pending"]
        approved = await client.post(f"/v1/finance/credit-notes/{note}/approve", headers=second)
        assert approved.status_code == 200, approved.text

    # Partly credited: the invoice still bills the deal.
    await credit(invoice.json()["id"], 1000, "credited-cn-1")
    assert await to_bill() == {**billed, "quote": (number, False)}
    # Credited in full: the deal is to bill again, everywhere.
    await credit(invoice.json()["id"], total - 1000, "credited-cn-2")
    assert await to_bill() == unbilled(None)

    # Billed again from the quote; once that one is credited in full too, the quote keeps it (it
    # can't be raised from the quote twice) while the deal is still to bill, from the deal.
    made = await client.post(
        f"/v1/finance/invoices/from-quote/{quote['id']}",
        headers=owner.headers,
        json={"invoice_date": today, "due_date": today},
    )
    assert made.status_code == 201, made.text
    assert await to_bill() == {**billed, "quote": (made.json()["number"], False)}
    await credit(made.json()["id"], made.json()["total_paise"], "credited-cn-3")
    assert await to_bill() == unbilled(made.json()["number"])


async def test_a_written_off_invoice_still_bills_its_deal(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """A write-off (bad debt) is not a credit note: the sale was billed and not paid, so the deal
    stays invoiced on its quote, in Finance's picker and dialog, the uninvoiced list and the
    Advisor, whether written off in full or after a part credit."""
    owner = await signup(client, mailbox)
    second = await accept_new(
        client, await invite(client, mailbox, owner, "second@example.com", role="owner")
    )
    today = date.today().isoformat()

    async def billed_deal(key: str) -> tuple[str, str, dict[str, Any]]:
        deal_id = await _deal(client, owner, key)
        await _items(client, owner.headers, deal_id)
        quote = (
            await client.post(
                f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": True}
            )
        ).json()
        await client.patch(f"/v1/quotes/{quote['id']}", headers=owner.headers, json=YES)
        deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
        won = await client.put(
            f"/v1/deals/{deal_id}",
            headers=owner.headers,
            json={**{k: deal[k] for k in ("name", "amount", "version")}, "stage": "won"},
        )
        assert won.status_code == 200, won.text
        made = await client.post(
            f"/v1/finance/invoices/from-quote/{quote['id']}",
            headers=owner.headers,
            json={"invoice_date": today, "due_date": today},
        )
        assert made.status_code == 201, made.text
        return deal_id, quote["id"], made.json()

    async def note(invoice_id: str, kind: str, paise: int, key: str) -> None:
        raised = await client.post(
            f"/v1/finance/invoices/{invoice_id}/credit-notes",
            headers={**owner.headers, "Idempotency-Key": key},
            json={"amount_paise": paise, "kind": kind, "reason": "Settled", "noted_on": today},
        )
        assert raised.status_code == 201, raised.text
        [pending] = [n["id"] for n in raised.json()["credit_notes"] if n["status"] == "pending"]
        approved = await client.post(f"/v1/finance/credit-notes/{pending}/approve", headers=second)
        assert approved.status_code == 200, approved.text

    async def to_bill() -> set[str]:
        """The deals each screen says are still to bill; every screen must agree."""
        picker = {
            d["id"] for d in (await client.get("/v1/finance/deals", headers=owner.headers)).json()
        }
        listed = {
            d["id"]
            for d in (await client.get("/v1/deals?uninvoiced=true", headers=owner.headers)).json()
        }
        assert picker == listed
        advice = (await client.get("/v1/business/advisor", headers=owner.headers)).json()
        assert any(f["id"] == "won-not-invoiced" for f in advice["findings"]) is bool(picker)
        return picker

    written, written_quote, invoice = await billed_deal("written-off-1")
    await note(invoice["id"], "write-off", invoice["total_paise"], "wo-full")
    mixed, _, other = await billed_deal("written-off-2")
    await note(other["id"], "credit", 1000, "wo-part-credit")
    await note(other["id"], "write-off", other["total_paise"] - 1000, "wo-rest")
    assert await to_bill() == set()
    for deal_id in (written, mixed):
        dialog = (
            await client.get(f"/v1/finance/invoices?deals={deal_id}", headers=owner.headers)
        ).json()
        assert len(dialog) == 1, deal_id
    shown = (await client.get(f"/v1/quotes/{written_quote}", headers=owner.headers)).json()
    assert shown["invoiceNumber"] == invoice["number"]

    # A real credit note for all of it still puts the deal back to bill.
    credited, _, third = await billed_deal("written-off-3")
    await note(third["id"], "credit", third["total_paise"], "cn-full")
    assert await to_bill() == {credited}


async def test_an_invoice_needs_hsn_codes(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    """The company is not GST-registered here, so the quote may be accepted without codes; the
    invoice still needs them, and they are added on the accepted quote (test_crm_quotes.py)."""
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner, "hsn-1")
    await client.post(
        f"/v1/deals/{deal_id}/items",
        headers=owner.headers,
        json={"description": "Consulting", "unitPrice": "1000"},
    )
    quote = (
        await client.post(
            f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": True}
        )
    ).json()
    accepted = await client.patch(f"/v1/quotes/{quote['id']}", headers=owner.headers, json=YES)
    assert accepted.status_code == 200, accepted.text
    today = date.today().isoformat()
    refused = await client.post(
        f"/v1/finance/invoices/from-quote/{quote['id']}",
        headers=owner.headers,
        json={"invoice_date": today, "due_date": today},
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "hsn_missing"


async def test_owner_change_and_credit_splits(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    async with admin_engine.connect() as db:
        rep_id = await db.scalar(text("SELECT id FROM users WHERE email = 'rep@example.com'"))
    deal_id = await _deal(client, owner, "split-1")
    await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={"name": "Order split-1", "amount": "10000", "stage": "new", "version": 1},
    )
    path = f"/v1/deals/{deal_id}/splits"
    default = (await client.get(path, headers=owner.headers)).json()
    assert [(s["userId"], s["sharePct"]) for s in default] == [(str(owner.user_id), "100.00")]

    bad_total = await client.put(
        path,
        headers=owner.headers,
        json={
            "splits": [
                {"userId": str(owner.user_id), "sharePct": "60"},
                {"userId": str(rep_id), "sharePct": "30"},
            ]
        },
    )
    assert bad_total.json()["error"]["code"] == "split_total"
    no_owner = await client.put(
        path, headers=owner.headers, json={"splits": [{"userId": str(rep_id), "sharePct": "100"}]}
    )
    assert no_owner.json()["error"]["code"] == "split_owner"
    split = await client.put(
        path,
        headers=owner.headers,
        json={
            "splits": [
                {"userId": str(owner.user_id), "sharePct": "70"},
                {"userId": str(rep_id), "sharePct": "30"},
            ]
        },
    )
    assert split.status_code == 200, split.text
    assert {s["amount"] for s in split.json()} == {"7000.00", "3000.00"}
    # A rep without leads:assign cannot set credit.
    assert (await client.put(path, headers=rep, json={"splits": []})).status_code == 403

    moved = await client.put(
        f"/v1/deals/{deal_id}/owner", headers=owner.headers, json={"ownerId": str(rep_id)}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["ownerId"] == str(rep_id)
    # The rep now sees it, with all the credit; the old split was cleared.
    after = (await client.get(path, headers=rep)).json()
    assert [(s["userId"], s["sharePct"]) for s in after] == [(str(rep_id), "100.00")]
    async with admin_engine.connect() as db:
        lead_owner = await db.scalar(
            text("SELECT l.owner_id FROM leads l JOIN deals d ON d.lead_id = l.id WHERE d.id = :d"),
            {"d": int(deal_id)},
        )
    assert lead_owner == rep_id


async def test_deal_type_next_step_and_forecast_category(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    deal_id = await _deal(client, owner, "details-1")
    base = {"name": "Order details-1", "amount": "0", "stage": "new"}
    saved = await client.put(
        f"/v1/deals/{deal_id}",
        headers=owner.headers,
        json={
            **base,
            "version": 1,
            "dealType": "renewal",
            "nextStep": "Send revised rates",
            "forecastCategory": "commit",
        },
    )
    assert saved.status_code == 200, saved.text
    deal = saved.json()
    assert (deal["dealType"], deal["nextStep"], deal["forecastCategory"]) == (
        "renewal",
        "Send revised rates",
        "commit",
    )
    assert deal["forecastCategoryLocked"] is True and deal["version"] == 2
    auto = (
        await client.put(
            f"/v1/deals/{deal_id}",
            headers=owner.headers,
            json={**base, "version": 2, "forecastCategory": "auto"},
        )
    ).json()
    assert auto["forecastCategory"] == "pipeline" and auto["forecastCategoryLocked"] is False
    # Not sent means unchanged.
    assert auto["dealType"] == "renewal" and auto["nextStep"] == "Send revised rates"


async def test_the_printed_quote_shows_only_recorded_details(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    deal_id = await _deal(client, owner, "print-1", company="Acme Traders")
    await _items(client, owner.headers, deal_id)
    await _buyer_gstin(client, owner, KARNATAKA)
    quote = (
        await client.post(
            f"/v1/deals/{deal_id}/quote", headers=owner.headers, json={"sameState": False}
        )
    ).json()
    doc = (await client.get(f"/v1/quotes/{quote['id']}/document", headers=owner.headers)).json()[
        "document"
    ]
    # The company's GSTIN was never recorded: it is shown as missing, never made up.
    assert doc["seller"]["gstin"] == "" and doc["bank"] is None
    assert doc["billTo"]["gstin"] == KARNATAKA and doc["billTo"]["state"] == "Karnataka"
    assert doc["billTo"]["company"] == "Acme Traders"
    assert doc["totals"]["igst"] == "324.51"
    assert (await client.get(f"/v1/quotes/{quote['id']}/document", headers=rep)).status_code == 404
