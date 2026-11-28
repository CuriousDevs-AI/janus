"""Phase 2, customers: consent with its source, and invoices that belong to one customer by id
(docs/plans/crm-sales-readiness.md)."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import signup

LINE = {
    "item": "Festive staples pack",
    "hsn": "1904",
    "qty": 1,
    "rate_paise": 100000,
    "gst_rate": 0,
}


async def _customer(
    client: httpx.AsyncClient, headers: dict[str, str], key: str, phone: str
) -> dict:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": key},
        json={"name": f"Buyer {key}", "phone": phone, "company": "Shared Traders"},
    )
    assert made.status_code == 201, made.text
    return made.json()


async def test_opting_in_needs_where_the_permission_came_from(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await _customer(client, owner.headers, "c-1", "9000001001")
    url = f"/v1/contacts/{lead['customerId']}/consent"

    bare = await client.patch(url, headers=owner.headers, json={"emailOptIn": True})
    assert bare.status_code == 422
    assert bare.json()["error"]["code"] == "consent_source_required"

    granted = await client.patch(
        url,
        headers=owner.headers,
        json={"emailOptIn": True, "whatsappOptIn": True, "consentSource": "Website form"},
    )
    assert granted.status_code == 200, granted.text
    assert granted.json()["emailOptIn"] and granted.json()["whatsappOptIn"]

    clash = await client.patch(
        url, headers=owner.headers, json={"emailOptIn": True, "doNotContact": True}
    )
    assert clash.status_code == 422


async def test_an_invoice_from_a_deal_belongs_to_that_customer_only(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    first = await _customer(client, owner.headers, "c-2", "9000001002")
    second = await _customer(client, owner.headers, "c-3", "9000001003")
    deal = await client.post(
        f"/v1/leads/{first['id']}/deal",
        headers=owner.headers,
        json={"name": "Order", "amount": "1000", "stage": "qualified"},
    )
    assert deal.status_code == 200, deal.text

    # Raised from the first customer's deal, to the company both of them work at.
    invoice = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, "Idempotency-Key": "inv-link"},
        json={
            "customer": "Buyer c-2",
            "customer_company": "Shared Traders",
            "deal_ref": deal.json()["id"],
            "invoice_date": "2026-11-20",
            "due_date": "2026-12-20",
            "same_state": True,
            "lines": [LINE],
        },
    )
    assert invoice.status_code == 201, invoice.text

    mine = (
        await client.get(f"/v1/contacts/{first['customerId']}/account", headers=owner.headers)
    ).json()
    theirs = (
        await client.get(f"/v1/contacts/{second['customerId']}/account", headers=owner.headers)
    ).json()
    assert mine["invoices"] == 1
    assert theirs["invoices"] == 0
