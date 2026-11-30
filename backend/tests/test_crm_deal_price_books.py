"""Price books on a deal's Pricing tab and on the customer: a new line takes the deal's book, else
the customer's, else the default, at the tier for its quantity (the server works it out); selling
below the book counts as discount against the deal owner's role limit and the quote made from the
deal goes to approval; choosing a customer's book is a manager's call and audited; field security
and each company's books stay their own."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

H = dict[str, str]


@pytest.fixture(autouse=True)
async def clear_products(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """Products are not cleared by the shared clean-up (no tenant cascade)."""
    yield
    async with admin_engine.begin() as conn:
        await conn.execute(text("TRUNCATE crm_products CASCADE"))


async def _product(client: httpx.AsyncClient, who: H, name: str, price: str) -> str:
    made = await client.post(
        "/v1/products",
        headers=who,
        json={"name": name, "unitPrice": price, "hsn": "9403", "taxPct": "18"},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _deal(client: httpx.AsyncClient, who: H, key: str) -> tuple[str, str]:
    lead = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": key},
        json={
            "name": f"Ravi {key}",
            "phone": f"9100{abs(hash(key)) % 1000000:06d}",
            "company": "Acme Traders",
        },
    )
    assert lead.status_code in (200, 201), lead.text
    deal = await client.post(
        f"/v1/leads/{lead.json()['id']}/deal",
        headers=who,
        json={"name": f"Order {key}", "amount": "0", "stage": "new"},
    )
    assert deal.status_code == 200, deal.text
    deal_id = str(deal.json()["id"])
    applies = await client.get(f"/v1/deals/{deal_id}/price-book", headers=who)
    assert applies.status_code == 200, applies.text
    return deal_id, str(applies.json()["contactId"])


async def _book(
    client: httpx.AsyncClient, who: H, name: str, entries: list[dict[str, Any]], **extra: Any
) -> str:
    made = await client.post(
        "/v1/price-books", headers=who, json={"name": name, "entries": entries, **extra}
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _assign(
    client: httpx.AsyncClient, who: H, kind: str, record: str, book: str | None
) -> httpx.Response:
    return await client.put(
        "/v1/price-books/assign",
        headers=who,
        json={"kind": kind, "recordId": record, "priceBookId": book},
    )


async def _line(
    client: httpx.AsyncClient, who: H, deal_id: str, product: str | None, **body: Any
) -> httpx.Response:
    return await client.post(
        f"/v1/deals/{deal_id}/items",
        headers=who,
        json={"productId": product, "gstRate": 18, "hsn": "9403", **body},
    )


async def _price(client: httpx.AsyncClient, who: H, deal_id: str, product: str, qty: str) -> Any:
    got = await client.get(
        f"/v1/deals/{deal_id}/line-price?productId={product}&quantity={qty}", headers=who
    )
    assert got.status_code == 200, got.text
    return got.json()


async def _actions(admin_engine: AsyncEngine, prefix: str) -> list[dict[str, Any]]:
    async with admin_engine.connect() as db:
        rows = (
            await db.execute(
                text("SELECT action, details FROM audit_log WHERE action LIKE :p ORDER BY id"),
                {"p": f"{prefix}%"},
            )
        ).all()
    return [{"action": a, **(d or {})} for a, d in rows]


async def test_a_deal_line_takes_the_deal_then_customer_then_default_book_by_tier(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    rack = await _product(client, h, "Steel rack", "1000")
    await _book(
        client,
        h,
        "Retail",
        [
            {"productId": rack, "minQty": "1", "unitPrice": "950"},
            {"productId": rack, "minQty": "10", "unitPrice": "900"},
        ],
        isDefault=True,
    )
    wholesale = await _book(client, h, "Wholesale", [{"productId": rack, "unitPrice": "800"}])
    distributor = await _book(
        client,
        h,
        "Distributor",
        [
            {"productId": rack, "minQty": "1", "unitPrice": "700"},
            {"productId": rack, "minQty": "10", "unitPrice": "650"},
        ],
    )
    export = await _book(
        client, h, "Export USD", [{"productId": rack, "unitPrice": "12"}], currency="USD"
    )
    deal_id, contact = await _deal(client, h, "dpb-1")

    # The default book, by quantity tier.
    p = await _price(client, h, deal_id, rack, "1")
    assert (p["unitPrice"], p["source"], p["priceBookName"]) == ("950.00", "default", "Retail")
    assert (await _price(client, h, deal_id, rack, "12"))["unitPrice"] == "900.00"

    # A catalogue line sent without a price takes the book's; the server says which book.
    first = await _line(client, h, deal_id, rack, quantity="2")
    assert first.status_code == 201, first.text
    f = first.json()
    assert (f["unitPrice"], f["listPrice"], f["priceBookName"]) == ("950.00", "950.00", "Retail")
    assert f["bookDiscountPct"] == "0.00" and f["needsApproval"] is False

    # The customer's book wins over the default, the deal's over the customer's.
    assert (await _assign(client, h, "contact", contact, wholesale)).status_code == 200
    p = await _price(client, h, deal_id, rack, "1")
    assert (p["unitPrice"], p["source"]) == ("800.00", "customer")
    assert (await _assign(client, h, "deal", deal_id, distributor)).status_code == 200
    second = (await _line(client, h, deal_id, rack, quantity="1")).json()
    assert (second["unitPrice"], second["priceBookName"]) == ("700.00", "Distributor")
    # A dollar book never prices a rupee line, and says so.
    assert (await _assign(client, h, "deal", deal_id, export)).status_code == 200
    p = await _price(client, h, deal_id, rack, "1")
    assert p["unitPrice"] == "800.00" and "USD" in (p["note"] or "")
    assert (await _assign(client, h, "deal", deal_id, distributor)).status_code == 200

    # A new quantity reaches another tier: a line sold at the book's price moves with it.
    moved = await client.put(
        f"/v1/deals/{deal_id}/items/{second['id']}", headers=h, json={"quantity": "12"}
    )
    assert moved.status_code == 200, moved.text
    assert (moved.json()["unitPrice"], moved.json()["listPrice"]) == ("650.00", "650.00")

    # A typed price is kept and measured from the book.
    typed = (await _line(client, h, deal_id, rack, quantity="1", unitPrice="630")).json()
    assert (typed["unitPrice"], typed["listPrice"], typed["bookDiscountPct"]) == (
        "630.00",
        "700.00",
        "10.00",
    )
    # A typed-in line (no product) needs a price.
    bad = await _line(client, h, deal_id, None, description="Installation")
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "item_needs_price"

    # Taking the deal's book off and asking for book prices again: the customer's book applies.
    await _assign(client, h, "deal", deal_id, None)
    repriced = await client.post(f"/v1/deals/{deal_id}/items/book-prices", headers=h)
    assert repriced.status_code == 200, repriced.text
    assert {(i["unitPrice"], i["priceBookName"]) for i in repriced.json()} == {
        ("800.00", "Wholesale")
    }
    deal = (await client.get(f"/v1/deals/{deal_id}", headers=h)).json()
    # 2 + 12 + 1 racks at 800.
    assert deal["amount"] == "12000.00"

    # The quote made from the deal keeps the deal's price and measures it from the book.
    items = repriced.json()
    await client.put(
        f"/v1/deals/{deal_id}/items/{items[0]['id']}", headers=h, json={"unitPrice": "760"}
    )
    quote = await client.post(f"/v1/deals/{deal_id}/quote", headers=h, json={"sameState": True})
    assert quote.status_code == 201, quote.text
    first_line = quote.json()["items"][0]
    assert (first_line["unitPrice"], first_line["listPrice"]) == ("760.00", "800.00")

    actions = {a["action"] for a in await _actions(admin_engine, "deal.item")}
    assert {"deal.item_added", "deal.item_updated", "deal.items_repriced"} <= actions


async def test_selling_below_the_book_on_a_deal_needs_approval_above_the_role_limit(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    h = owner.headers
    rack = await _product(client, h, "Steel rack", "1000")
    await _book(client, h, "Retail", [{"productId": rack, "unitPrice": "1000"}], isDefault=True)
    saved = await client.put(
        "/v1/quotes/discount-limits", headers=h, json={"limits": [{"role": "agent", "maxPct": "5"}]}
    )
    assert saved.status_code == 200, saved.text

    deal_id, _ = await _deal(client, rep, "dpb-lim")
    assert (await _price(client, rep, deal_id, rack, "1"))["limitPct"] == "5.00"
    within = (await _line(client, rep, deal_id, rack, quantity="2", unitPrice="980")).json()
    assert within["bookDiscountPct"] == "2.00" and within["needsApproval"] is False
    assert within["limitPct"] == "5.00"
    # 900 against a book price of 1000 is 10% off, above the agent's 5%.
    below = (await _line(client, rep, deal_id, rack, quantity="2", unitPrice="900")).json()
    assert below["bookDiscountPct"] == "10.00" and below["needsApproval"] is True
    # A line discount on the book price counts the same way.
    line_off = (await _line(client, rep, deal_id, rack, quantity="1", discountPct="8")).json()
    assert line_off["unitPrice"] == "1000.00" and line_off["needsApproval"] is True

    q = await client.post(f"/v1/deals/{deal_id}/quote", headers=rep, json={"sameState": True})
    assert q.status_code == 201, q.text
    assert q.json()["maxDiscountPct"] == "10.00"
    assert q.json()["approval"]["state"] == "required"

    # A higher role limit clears the same prices.
    await client.put(
        "/v1/quotes/discount-limits",
        headers=h,
        json={"limits": [{"role": "agent", "maxPct": "15"}]},
    )
    listed = (await client.get(f"/v1/deals/{deal_id}/items", headers=rep)).json()
    assert not any(i["needsApproval"] for i in listed)


async def test_choosing_a_customers_book_is_a_managers_call_and_shows_in_the_customer_list(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "mgr@example.com", "manager")
    )
    h = owner.headers
    rack = await _product(client, h, "Steel rack", "1000")
    retail = await _book(
        client, h, "Retail", [{"productId": rack, "unitPrice": "950"}], isDefault=True
    )
    wholesale = await _book(client, h, "Wholesale", [{"productId": rack, "unitPrice": "800"}])
    _, reps_contact = await _deal(client, rep, "dpb-perm-rep")
    _, mgr_contact = await _deal(client, manager, "dpb-perm-mgr")

    # A rep sees which book applies but cannot choose one.
    seen = await client.get(f"/v1/contacts/{reps_contact}/price-book", headers=rep)
    assert seen.status_code == 200, seen.text
    s = seen.json()
    assert s["canAssign"] is False and s["customerBook"] is None
    assert (s["effectiveBookName"], s["source"]) == ("Retail", "default")
    refused = await _assign(client, rep, "contact", reps_contact, wholesale)
    assert refused.status_code == 403

    # A sales manager (quotes:approve) and the owner (settings:manage) can.
    assert (await _assign(client, manager, "contact", mgr_contact, wholesale)).status_code == 200
    assert (await _assign(client, h, "contact", reps_contact, wholesale)).status_code == 200
    s = (await client.get(f"/v1/contacts/{reps_contact}/price-book", headers=h)).json()
    assert s["canAssign"] is True and s["customerBook"]["priceBookName"] == "Wholesale"
    assert (s["effectiveBookName"], s["source"]) == ("Wholesale", "customer")
    logged = [
        a for a in await _actions(admin_engine, "price_book.assigned") if a.get("kind") == "contact"
    ]
    assert {int(a["record_id"]) for a in logged} == {int(reps_contact), int(mgr_contact)}

    # The customer list shows each customer's book and filters by it.
    rows = (await client.get("/v1/customers", headers=h)).json()
    by_id = {r["contactId"]: r for r in rows}
    assert by_id[reps_contact]["priceBookName"] == "Wholesale"
    only = (await client.get(f"/v1/customers?price_book_id={wholesale}", headers=h)).json()
    assert {r["contactId"] for r in only} == {reps_contact, mgr_contact}
    none = await client.get(f"/v1/customers?price_book_id={retail}", headers=h)
    assert none.json() == [] and none.headers["X-Total-Count"] == "0"


async def test_field_security_hides_or_locks_book_prices_on_deal_lines(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    h = owner.headers
    rack = await _product(client, h, "Steel rack", "1000")
    await _book(client, h, "Retail", [{"productId": rack, "unitPrice": "950"}], isDefault=True)
    deal_id, _ = await _deal(client, rep, "dpb-fls")
    made = await _line(client, rep, deal_id, rack, quantity="1", unitPrice="900")
    assert made.status_code == 201, made.text

    roles = (await client.get("/v1/field-access", headers=h)).json()["roles"]
    agent = next(r["id"] for r in roles if r["name"] == "agent")
    saved = await client.put(
        f"/v1/field-access/{agent}",
        headers=h,
        json={"fields": {"amount": "read", "discount": "hidden"}},
    )
    assert saved.status_code == 200, saved.text

    # Discount hidden: the line's discount from the book and its approval flag are gone.
    listed = (await client.get(f"/v1/deals/{deal_id}/items", headers=rep)).json()
    assert listed[0]["unitPrice"] == "900.00" and listed[0]["listPrice"] == "950.00"
    for key in ("discountPct", "bookDiscountPct", "needsApproval", "limitPct"):
        assert key not in listed[0]
    # Amount read only: no new line, and no taking the book prices again.
    assert (await _line(client, rep, deal_id, rack, quantity="1")).status_code == 403
    again = await client.post(f"/v1/deals/{deal_id}/items/book-prices", headers=rep)
    assert again.status_code == 403
    assert (await client.get(f"/v1/deals/{deal_id}/items", headers=rep)).json()[0][
        "unitPrice"
    ] == "900.00"

    # Amount hidden: no prices at all.
    await client.put(f"/v1/field-access/{agent}", headers=h, json={"fields": {"amount": "hidden"}})
    p = (await client.get(f"/v1/deals/{deal_id}/line-price?productId={rack}", headers=rep)).json()
    assert "unitPrice" not in p and "listPrice" not in p and p["priceBookName"] == "Retail"
    listed = (await client.get(f"/v1/deals/{deal_id}/items", headers=rep)).json()
    assert "unitPrice" not in listed[0] and "listPrice" not in listed[0]


async def test_deal_and_customer_price_books_stay_in_their_company(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    first = await signup(client, mailbox)
    second = await signup(client, mailbox, "other@example.com")
    rack = await _product(client, first.headers, "Steel rack", "1000")
    theirs = await _book(
        client, first.headers, "Retail", [{"productId": rack, "unitPrice": "900"}], isDefault=True
    )
    deal_id, contact = await _deal(client, first.headers, "dpb-iso-1")
    other_deal, other_contact = await _deal(client, second.headers, "dpb-iso-2")
    s = second.headers

    assert (
        await client.get(f"/v1/deals/{deal_id}/line-price?productId={rack}", headers=s)
    ).status_code == 404
    assert (await client.get(f"/v1/contacts/{contact}/price-book", headers=s)).status_code == 404
    # Another company's product and book are not found from here.
    assert (await _line(client, s, other_deal, rack, quantity="1")).status_code == 404
    assert (
        await client.get(f"/v1/deals/{other_deal}/line-price?productId={rack}", headers=s)
    ).status_code == 404
    assert (await _assign(client, s, "contact", other_contact, theirs)).status_code == 404
    assert (await _assign(client, s, "contact", contact, None)).status_code == 404
    assert (
        await client.post(f"/v1/deals/{deal_id}/items/book-prices", headers=s)
    ).status_code == 404
    mine = (await client.get(f"/v1/contacts/{other_contact}/price-book", headers=s)).json()
    assert mine["effectiveBookName"] is None and mine["source"] == "none"
    assert (await client.get(f"/v1/customers?price_book_id={theirs}", headers=s)).json() == []
