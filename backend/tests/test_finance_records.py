import asyncio

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

INVOICE = {
    "customer": "Kavita Rao",
    "customer_company": "Northstar Retail",
    "invoice_date": "2026-10-01",
    "due_date": "2026-10-31",
    "same_state": True,
    "lines": [
        {
            "item": "Festive staples pack",
            "hsn": "1904",
            "qty": 40,
            "rate_paise": 120000,
            "gst_rate": 12,
        },
        {"item": "Gift hamper", "hsn": "2106", "qty": 10, "rate_paise": 240000, "gst_rate": 18},
    ],
}
# Taxable 72,000.00; CGST and SGST 5,040.00 each; total 82,080.00 (in paise).
TOTAL = 8208000
PAYMENT = {
    "amount_paise": 3000000,
    "method": "UPI",
    "reference": "UPI-88213",
    "paid_on": "2026-10-10",
}


def _key(value: str) -> dict[str, str]:
    return {"Idempotency-Key": value}


async def _invoice(client: httpx.AsyncClient, owner: Account, key: str = "inv-1") -> dict:
    created = await client.post(
        "/v1/finance/invoices", headers={**owner.headers, **_key(key)}, json=INVOICE
    )
    assert created.status_code == 201, created.text
    return created.json()


async def test_invoice_totals_are_worked_out_on_the_server(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    body = await _invoice(client, owner)
    assert body["number"] == "INV-2026-0101"
    assert body["taxable_paise"] == 7200000
    assert body["cgst_paise"] == 504000 and body["sgst_paise"] == 504000
    assert body["igst_paise"] == 0
    assert body["total_paise"] == TOTAL and body["due_paise"] == TOTAL

    again = await client.post(
        "/v1/finance/invoices", headers={**owner.headers, **_key("inv-1")}, json=INVOICE
    )
    assert again.status_code == 200 and again.json()["id"] == body["id"]
    listed = (await client.get("/v1/finance/invoices", headers=owner.headers)).json()
    assert len(listed) == 1

    async with admin_engine.connect() as admin:
        actions = (
            (
                await admin.execute(
                    text("SELECT action FROM audit_log WHERE action LIKE 'finance.invoice%'")
                )
            )
            .scalars()
            .all()
        )
    assert actions == ["finance.invoice_created"]


async def test_other_state_invoices_charge_igst(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    other_state = {**INVOICE, "same_state": False}
    created = await client.post(
        "/v1/finance/invoices", headers={**owner.headers, **_key("inv-igst")}, json=other_state
    )
    assert created.status_code == 201
    assert created.json()["igst_paise"] == 1008000
    assert created.json()["cgst_paise"] == 0 and created.json()["sgst_paise"] == 0


async def test_two_people_billing_the_same_thing_at_once_get_one_invoice(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)

    async def raised(key: str) -> httpx.Response:
        return await client.post(
            "/v1/finance/invoices", headers={**owner.headers, **_key(key)}, json=INVOICE
        )

    same = await asyncio.gather(*(raised("quotation:qt-1") for _ in range(3)))
    assert sorted(r.status_code for r in same) == [200, 200, 201]
    assert len({r.json()["id"] for r in same}) == 1
    # Different ones at once each get their own number.
    others = await asyncio.gather(*(raised(f"quotation:qt-{n}") for n in range(2, 5)))
    assert [r.status_code for r in others] == [201] * 3
    assert len({r.json()["number"] for r in [same[0], *others]}) == 4
    # Asked again with other tax, it is told which invoice bills it, and nothing is made.
    changed = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, **_key("quotation:qt-1")},
        json={**INVOICE, "customer": "Someone Else"},
    )
    assert changed.status_code == 409
    assert same[0].json()["number"] in changed.json()["error"]["message"]
    assert len((await client.get("/v1/finance/invoices", headers=owner.headers)).json()) == 4


async def test_the_invoices_of_given_deals_are_listed_for_the_new_invoice_dialog(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    await _invoice(client, owner, "no-deal")
    billed = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, **_key("deal-7")},
        json={**INVOICE, "deal_ref": "7"},
    )
    assert billed.status_code == 201, billed.text
    listed = (await client.get("/v1/finance/invoices?deals=7,8", headers=owner.headers)).json()
    assert [(i["number"], i["deal_ref"], i["due_paise"]) for i in listed] == [
        (billed.json()["number"], "7", TOTAL)
    ]
    assert (await client.get("/v1/finance/invoices?deals=8", headers=owner.headers)).json() == []
    assert len((await client.get("/v1/finance/invoices", headers=owner.headers)).json()) == 2
    bad = await client.get("/v1/finance/invoices?deals=7;drop", headers=owner.headers)
    assert bad.status_code == 422


async def test_payments_reduce_what_is_due_and_a_retry_books_once(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    invoice = await _invoice(client, owner)
    url = f"/v1/finance/invoices/{invoice['id']}/payments"
    first = await client.post(url, headers={**owner.headers, **_key("pay-1")}, json=PAYMENT)
    again = await client.post(url, headers={**owner.headers, **_key("pay-1")}, json=PAYMENT)
    assert first.status_code == 201, first.text
    assert again.status_code == 200
    assert first.json()["paid_paise"] == 3000000
    assert first.json()["due_paise"] == TOTAL - 3000000
    assert len(first.json()["payments"]) == 1

    changed = await client.post(
        url, headers={**owner.headers, **_key("pay-1")}, json={**PAYMENT, "amount_paise": 1}
    )
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "idempotency_conflict"


async def test_a_payment_more_than_is_due_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    invoice = await _invoice(client, owner)
    url = f"/v1/finance/invoices/{invoice['id']}/payments"
    over = await client.post(
        url, headers={**owner.headers, **_key("over")}, json={**PAYMENT, "amount_paise": TOTAL + 1}
    )
    assert over.status_code == 422 and over.json()["error"]["code"] == "over_payment"
    exact = await client.post(
        url, headers={**owner.headers, **_key("exact")}, json={**PAYMENT, "amount_paise": TOTAL}
    )
    assert exact.status_code == 201 and exact.json()["due_paise"] == 0


async def test_credit_notes_need_another_approver_and_pending_notes_do_not_reduce_due(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    second = await accept_new(
        client, await invite(client, mailbox, owner, "second@example.com", role="owner")
    )
    invoice = await _invoice(client, owner)
    url = f"/v1/finance/invoices/{invoice['id']}/credit-notes"
    note_body = {
        "amount_paise": 1000000,
        "kind": "credit",
        "reason": "Two cartons damaged",
        "noted_on": "2026-10-12",
    }
    raised = await client.post(url, headers={**owner.headers, **_key("cn-1")}, json=note_body)
    assert raised.status_code == 201, raised.text
    # A pending credit note does not reduce what is due (correctness.md).
    assert raised.json()["due_paise"] == TOTAL
    note = raised.json()["credit_notes"][0]
    assert note["number"] == "CN-2026-0101" and note["status"] == "pending"

    own = await client.post(f"/v1/finance/credit-notes/{note['id']}/approve", headers=owner.headers)
    assert own.status_code == 403 and own.json()["error"]["code"] == "self_approval"

    approved = await client.post(f"/v1/finance/credit-notes/{note['id']}/approve", headers=second)
    assert approved.status_code == 200
    assert approved.json()["credit_notes"][0]["approved_by"]
    # Once approved, the credit note reduces what is due.
    assert approved.json()["due_paise"] == TOTAL - 1000000
    again = await client.post(f"/v1/finance/credit-notes/{note['id']}/approve", headers=second)
    assert again.status_code == 409 and again.json()["error"]["code"] == "not_pending"


async def test_a_credit_note_can_be_rejected_with_a_reason(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    second = await accept_new(
        client, await invite(client, mailbox, owner, "second@example.com", role="owner")
    )
    invoice = await _invoice(client, owner)
    url = f"/v1/finance/invoices/{invoice['id']}/credit-notes"
    raised = await client.post(
        url,
        headers={**owner.headers, **_key("wo-1")},
        json={
            "amount_paise": 500000,
            "kind": "write-off",
            "reason": "Customer closed",
            "noted_on": "2026-10-12",
        },
    )
    assert raised.status_code == 201
    note = raised.json()["credit_notes"][0]
    assert note["number"] == "WO-2026-0101"
    no_reason = await client.post(
        f"/v1/finance/credit-notes/{note['id']}/reject", headers=second, json={"reason": "no"}
    )
    assert no_reason.status_code == 422
    rejected = await client.post(
        f"/v1/finance/credit-notes/{note['id']}/reject",
        headers=second,
        json={"reason": "Customer has not closed the account"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["credit_notes"][0]["status"] == "rejected"
    assert rejected.json()["due_paise"] == TOTAL


async def test_credit_notes_and_write_offs_cannot_go_past_the_amount_owed(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    invoice = await _invoice(client, owner)
    url = f"/v1/finance/invoices/{invoice['id']}/credit-notes"
    too_much = await client.post(
        url,
        headers={**owner.headers, **_key("big")},
        json={
            "amount_paise": TOTAL + 1,
            "kind": "credit",
            "reason": "Too much",
            "noted_on": "2026-10-12",
        },
    )
    assert too_much.status_code == 422 and too_much.json()["error"]["code"] == "over_credit"
    write_off = await client.post(
        url,
        headers={**owner.headers, **_key("wo-big")},
        json={
            "amount_paise": TOTAL + 1,
            "kind": "write-off",
            "reason": "Gone",
            "noted_on": "2026-10-12",
        },
    )
    assert write_off.status_code == 422 and write_off.json()["error"]["code"] == "over_write_off"


async def test_only_billing_managers_see_or_move_invoices(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    invoice = await _invoice(client, owner)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    assert (await client.get("/v1/finance/invoices", headers=agent)).status_code == 403
    denied = await client.post(
        f"/v1/finance/invoices/{invoice['id']}/payments",
        headers={**agent, **_key("agent-pay")},
        json=PAYMENT,
    )
    assert denied.status_code == 403


async def test_invalid_money_and_missing_keys_are_refused(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    invoice = await _invoice(client, owner)
    bad_dates = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, **_key("dates")},
        json={**INVOICE, "due_date": "2026-09-01"},
    )
    assert (
        bad_dates.status_code == 422 and bad_dates.json()["error"]["code"] == "due_before_invoice"
    )
    bad_gst = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, **_key("gst")},
        json={**INVOICE, "lines": [{**INVOICE["lines"][0], "gst_rate": 30}]},
    )
    assert bad_gst.status_code == 422
    no_key = await client.post("/v1/finance/invoices", headers=owner.headers, json=INVOICE)
    assert no_key.status_code == 422
    fractional = await client.post(
        f"/v1/finance/invoices/{invoice['id']}/payments",
        headers={**owner.headers, **_key("frac")},
        json={**PAYMENT, "amount_paise": 10.5},
    )
    assert fractional.status_code == 422
    barter = await client.post(
        f"/v1/finance/invoices/{invoice['id']}/payments",
        headers={**owner.headers, **_key("barter")},
        json={**PAYMENT, "method": "Barter"},
    )
    assert barter.status_code == 422
    listed = (await client.get("/v1/finance/invoices", headers=owner.headers)).json()
    assert listed[0]["paid_paise"] == 0


async def test_another_company_cannot_see_or_pay_the_invoice(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    invoice = await _invoice(client, owner)
    other = await signup(client, mailbox, "other@example.com")
    assert (await client.get("/v1/finance/invoices", headers=other.headers)).json() == []
    paid = await client.post(
        f"/v1/finance/invoices/{invoice['id']}/payments",
        headers={**other.headers, **_key("steal")},
        json=PAYMENT,
    )
    assert paid.status_code == 404
    listed = (await client.get("/v1/finance/invoices", headers=owner.headers)).json()
    assert listed[0]["paid_paise"] == 0


async def test_petty_cash_pays_an_expense_with_its_gst(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    topped = await client.post(
        "/v1/finance/petty-cash",
        headers=owner.headers,
        json={"date": "2026-10-01", "amount": "1000"},
    )
    assert topped.status_code == 201, topped.text
    expense = {
        "date": "2026-10-02",
        "category": "Travel",
        "payee": "Auto fare",
        "gstRate": 18,
        "paidFrom": "petty cash",
    }
    # ₹900 with 18% GST is ₹1,062 out of the till: more than the ₹1,000 float.
    short = await client.post(
        "/v1/finance/expenses", headers=owner.headers, json={**expense, "amount": "900"}
    )
    assert short.status_code == 422, short.text
    assert "₹1,062.00" in short.json()["error"]["message"]
    paid = await client.post(
        "/v1/finance/expenses", headers=owner.headers, json={**expense, "amount": "500"}
    )
    assert paid.status_code == 201, paid.text
    # ₹590 left the till, so ₹410 is in hand and ₹400 with GST no longer fits.
    again = await client.post(
        "/v1/finance/expenses", headers=owner.headers, json={**expense, "amount": "400"}
    )
    assert again.status_code == 422, again.text
    assert "Petty cash has ₹410.00" in again.json()["error"]["message"]


async def test_a_credit_note_needs_only_those_who_may_decide_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    finance = await accept_new(
        client, await invite(client, mailbox, owner, "fm@example.com", role="finance_manager")
    )
    invoice = await _invoice(client, owner)
    raised = await client.post(
        f"/v1/finance/invoices/{invoice['id']}/credit-notes",
        headers={**owner.headers, **_key("cn-own")},
        json={
            "amount_paise": 100000,
            "kind": "credit",
            "reason": "Short supply",
            "noted_on": "2026-10-12",
        },
    )
    assert raised.status_code == 201, raised.text

    async def seen_by(headers: dict[str, str]) -> tuple[list[tuple[str, int, str | None]], str]:
        summary = await client.get("/v1/portfolio/summary", headers=headers)
        assert summary.status_code == 200, summary.text
        [company] = summary.json()["companies"]
        approvals = [(a["kind"], a["count"], a["waitingFor"]) for a in company["approvals"]]
        return approvals, " | ".join(item["text"] for item in company["attention"])

    # The Owner raised it, so it waits for the Finance manager and is not among what needs him.
    approvals, needs = await seen_by(owner.headers)
    assert approvals == [("credit_notes_elsewhere", 1, "Member")]
    assert "credit note" not in needs
    # The Finance manager may decide it: it needs her.
    approvals, needs = await seen_by(finance)
    assert approvals == [("credit_notes", 1, None)]
    assert "1 approval waiting: 1 credit note" in needs
