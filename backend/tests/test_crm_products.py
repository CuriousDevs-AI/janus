"""The product catalogue: paged and searched on the server with a true total, switched on and off
in bulk with one request, and changed only by people who run settings or approve discounts."""

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


@pytest.fixture(autouse=True)
async def clear_products(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """Products are not cleared by the shared clean-up (no tenant cascade)."""
    yield
    async with admin_engine.begin() as conn:
        await conn.execute(text("TRUNCATE crm_products CASCADE"))


async def _add(client: httpx.AsyncClient, headers: dict[str, str], **body: str) -> str:
    made = await client.post("/v1/products", headers=headers, json={"unitPrice": "100", **body})
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def test_the_list_is_paged_searched_and_counted_on_the_server(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    for i in range(7):
        await _add(client, h, name=f"Steel rack {i}", sku=f"RACK-{i}")
    await _add(client, h, name="Installation", unit="hour")
    await _add(client, h, name="Imported fan", description="[external] from a reseller")
    old = await _add(client, h, name="Old pipe")
    await client.patch(f"/v1/products/{old}", headers=h, json={"active": False})

    first = await client.get("/v1/products?limit=3", headers=h)
    assert first.status_code == 200
    assert first.headers["X-Total-Count"] == "9"  # active only, by default
    assert [p["name"] for p in first.json()] == ["Imported fan", "Installation", "Steel rack 0"]
    third = await client.get("/v1/products?limit=3&offset=6", headers=h)
    assert [p["name"] for p in third.json()] == ["Steel rack 4", "Steel rack 5", "Steel rack 6"]

    found = await client.get("/v1/products?q=rack-2", headers=h)
    assert [p["sku"] for p in found.json()] == ["RACK-2"] and found.headers["X-Total-Count"] == "1"
    # A % in the search is a character, not a wildcard.
    assert (await client.get("/v1/products?q=%25", headers=h)).json() == []

    inactive = await client.get("/v1/products?status=inactive", headers=h)
    assert [p["name"] for p in inactive.json()] == ["Old pipe"]
    every = await client.get("/v1/products?all=true&limit=1", headers=h)
    assert every.headers["X-Total-Count"] == "10" and len(every.json()) == 1

    service = await client.get("/v1/products?kind=service", headers=h)
    assert [p["name"] for p in service.json()] == ["Installation"]
    external = await client.get("/v1/products?kind=external", headers=h)
    assert [p["name"] for p in external.json()] == ["Imported fan"]
    own = await client.get("/v1/products?kind=in-house", headers=h)
    assert own.headers["X-Total-Count"] == "7"

    # Without a limit, pickers still get the whole active catalogue.
    assert len((await client.get("/v1/products", headers=h)).json()) == 9
    assert (await client.get("/v1/products?limit=501", headers=h)).status_code == 422

    summary = (await client.get("/v1/products/summary", headers=h)).json()
    assert summary["total"] == 10 and summary["active"] == 9 and summary["inactive"] == 1
    assert summary["missingSku"] == 3 and summary["averagePrice"] == "100.00"


async def test_bulk_switching_is_one_request_for_managers_only(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    rep = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    ids = [await _add(client, owner.headers, name=f"Item {i}") for i in range(3)]

    # A rep sees the catalogue but cannot change it.
    assert len((await client.get("/v1/products", headers=rep)).json()) == 3
    refused = await client.post(
        "/v1/products/bulk-active", headers=rep, json={"ids": ids, "active": False}
    )
    assert refused.status_code == 403

    # A manager (who approves discounts) switches them off in one go; already-off ones are not
    # counted again, and another company's ids are never touched.
    off = await client.post(
        "/v1/products/bulk-active", headers=manager, json={"ids": ids[:2], "active": False}
    )
    assert off.status_code == 200 and off.json() == {"updated": 2}
    again = await client.post(
        "/v1/products/bulk-active", headers=manager, json={"ids": ids, "active": False}
    )
    assert again.json() == {"updated": 1}
    assert (await client.get("/v1/products", headers=owner.headers)).json() == []
    on = await client.post(
        "/v1/products/bulk-active", headers=owner.headers, json={"ids": ids, "active": True}
    )
    assert on.json() == {"updated": 3}

    other = await signup(client, mailbox, "other@example.com")
    theirs = await client.post(
        "/v1/products/bulk-active", headers=other.headers, json={"ids": ids, "active": False}
    )
    assert theirs.json() == {"updated": 0}
    assert len((await client.get("/v1/products", headers=owner.headers)).json()) == 3

    empty = await client.post(
        "/v1/products/bulk-active", headers=owner.headers, json={"ids": [], "active": True}
    )
    assert empty.status_code == 422
