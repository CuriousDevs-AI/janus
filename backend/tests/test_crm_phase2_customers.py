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


async def test_people_at_one_company_share_one_account(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    for key, phone, company in (
        ("a-1", "9000001101", "Acme Traders"),
        ("a-2", "9000001102", "acme  traders"),
    ):
        made = await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": key},
            json={"name": f"Buyer {key}", "phone": phone, "company": company},
        )
        assert made.status_code == 201, made.text

    companies = (await client.get("/v1/accounts", headers=owner.headers)).json()
    assert [(c["name"], c["contacts"]) for c in companies] == [("Acme Traders", 2)]
    acme = companies[0]["id"]

    bad = await client.patch(f"/v1/accounts/{acme}", headers=owner.headers, json={"gstin": "123"})
    assert bad.status_code == 422
    renamed = await client.patch(
        f"/v1/accounts/{acme}",
        headers=owner.headers,
        json={
            "name": "Acme Traders Pvt Ltd",
            "gstin": "27abcde1234f1z0",
            "paymentTerms": "30 days",
        },
    )
    assert renamed.status_code == 200, renamed.text
    body = renamed.json()
    assert body["gstin"] == "27ABCDE1234F1Z0" and len(body["people"]) == 2

    person = body["people"][0]["id"]
    contact = (await client.get(f"/v1/contacts/{person}/detail", headers=owner.headers)).json()
    assert contact["contact"]["company"] == "Acme Traders Pvt Ltd"

    out = await client.put(
        f"/v1/contacts/{person}/company", headers=owner.headers, json={"accountId": None}
    )
    assert out.status_code == 204
    after = (await client.get(f"/v1/accounts/{acme}", headers=owner.headers)).json()
    assert len(after["people"]) == 1


async def test_a_rep_sees_only_companies_of_people_they_can_see(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    from tests.helpers import accept_new, invite

    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "own-co"},
        json={"name": "Owner buyer", "phone": "9000001201", "company": "Owner Co"},
    )
    await client.post(
        "/v1/leads",
        headers={**rep, "Idempotency-Key": "rep-co"},
        json={"name": "Rep buyer", "phone": "9000001202", "company": "Rep Co"},
    )
    seen = [c["name"] for c in (await client.get("/v1/accounts", headers=rep)).json()]
    assert seen == ["Rep Co"]
    hidden = [c for c in (await client.get("/v1/accounts", headers=owner.headers)).json()]
    owner_co = next(c["id"] for c in hidden if c["name"] == "Owner Co")
    assert (await client.get(f"/v1/accounts/{owner_co}", headers=rep)).status_code == 404


async def test_a_customer_whose_leads_were_deleted_still_opens_for_the_owner(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    from tests.helpers import accept_new, invite

    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _customer(client, rep, "leadless", "9000001301")
    contact = lead["customerId"]
    call = await client.post(
        "/v1/activities",
        headers=rep,
        json={
            "leadId": lead["id"],
            "contactId": contact,
            "kind": "call",
            "subject": "Called about rates",
            "done": True,
            "outcome": "connected",
        },
    )
    assert call.status_code == 201, call.text
    gone = await client.delete(f"/v1/leads/{lead['id']}", headers=owner.headers)
    assert gone.status_code == 204, gone.text

    # The Owner reaches the customer and the call kept on it; a rep does not.
    for path in ("", "/detail", "/journey"):
        assert (
            await client.get(f"/v1/contacts/{contact}{path}", headers=owner.headers)
        ).status_code == 200, path
        assert (await client.get(f"/v1/contacts/{contact}{path}", headers=rep)).status_code == 404
    detail = await client.get(f"/v1/contacts/{contact}/detail", headers=owner.headers)
    assert [a["subject"] for a in detail.json()["activities"]] == ["Called about rates"]
    edited = await client.patch(
        f"/v1/contacts/{contact}", headers=owner.headers, json={"company": "Kept Traders"}
    )
    assert edited.status_code == 200, edited.text
    # Its kept history stops a delete, saying what to do instead.
    kept = await client.delete(f"/v1/contacts/{contact}", headers=owner.headers)
    assert kept.status_code == 409 and kept.json()["error"]["code"] == "contact_has_history"
    assert "Archive the customer instead" in kept.json()["error"]["message"]
    archived = await client.post(f"/v1/contacts/{contact}/archive", headers=owner.headers)
    assert archived.status_code == 204, archived.text
