"""Documents added by several people at the same moment each get their own number, and one request
sent twice at once is one document (core/numbering)."""

import asyncio
from typing import Any

import httpx

from tests.conftest import Mailbox
from tests.helpers import signup
from tests.test_finance_bills import BILL, BOX
from tests.test_finance_funds import LINE, SMALL
from tests.test_finance_records import INVOICE


async def test_documents_added_at_once_each_get_their_own_number(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)

    async def post(path: str, key: str, body: dict[str, Any]) -> httpx.Response:
        headers = {**owner.headers, "Idempotency-Key": key}
        return await client.post(f"/v1/{path}", headers=headers, json=body)

    async def made(path: str, key: str, body: dict[str, Any]) -> dict[str, Any]:
        got = await post(path, key, body)
        assert got.status_code in (200, 201), got.text
        return dict(got.json())

    opening = {
        "items": [BOX],
        "batches": [],
        "movements": [
            {
                "key": "mv-1",
                "item_key": "itm-1",
                "location_id": 2,
                "qty": 1000,
                "reason": "Opening stock",
                "booked_on": "2026-10-01",
            }
        ],
    }
    await made("operations/import", "stock", opening)
    await made("finance/budget-lines", "line", LINE)
    dispatch = {
        "location_id": 2,
        "customer": "Metro Value Mart",
        "customer_company": "Metro Value Mart Pvt Ltd",
        "lines": [{"item_key": "itm-1", "qty": 40, "rate_paise": 2800}],
    }
    booked = await made("operations/dispatches", "first", dispatch)
    invoices = [(await made("finance/invoices", f"i-{n}", INVOICE))["id"] for n in range(4)]
    note = {"amount_paise": 1000, "kind": "credit", "reason": "Damaged", "noted_on": "2026-10-12"}
    transfer = {
        "item_key": "itm-1",
        "qty": 5,
        "from_location_id": 2,
        "to_location_id": 3,
        "transporter": "Blue Dart",
    }
    requisition = {
        "item_key": "itm-1",
        "qty": 10,
        "estimated_rate_paise": 4500,
        "location_id": 2,
        "budget_line_key": LINE["external_key"],
        "reason": "Festive dispatch packing",
    }
    order = {
        "vendor": "Gurugram Packaging Co",
        "location_id": 2,
        "lines": [{"item_key": "itm-1", "qty": 10, "rate_paise": 4500}],
    }
    back = {
        "dispatch_id": int(booked["id"]),
        "item_key": "itm-1",
        "qty": 1,
        "reason": "Crushed cartons",
    }
    count = {"location_id": 2, "lines": [{"item_key": "itm-1", "counted": 900}]}
    bill = {k: v for k, v in BILL.items() if k != "po_key"}
    # path -> what to send, and whether the request names its own record too ("key").
    documents: dict[str, tuple[dict[str, Any], bool]] = {
        "finance/bills": (bill, False),
        "finance/fund-requests": (SMALL, True),
        "operations/dispatches": (dispatch, False),
        "operations/returns": (back, False),
        "operations/transfers": (transfer, False),
        "operations/counts": (count, False),
        "operations/requisitions": (requisition, True),
        "operations/purchase-orders": (order, True),
    }
    for path, (body, named) in documents.items():
        sent = [{**body, "key": f"at-once-{n}"} if named else body for n in range(4)]
        got = await asyncio.gather(*(post(path, f"{path}-{n}", b) for n, b in enumerate(sent)))
        assert [r.status_code for r in got] == [201] * 4, (path, [r.text for r in got])
        assert len({r.json()["number"] for r in got}) == 4, path
        again = {**body, "key": "twice"} if named else body
        twice = await asyncio.gather(*(post(path, f"{path}-twice", again) for _ in range(3)))
        assert sorted(r.status_code for r in twice) == [200, 200, 201], (path, twice)
        assert len({r.json()["number"] for r in twice}) == 1, path

    # Credit notes on different invoices share one series.
    notes = await asyncio.gather(
        *(post(f"finance/invoices/{i}/credit-notes", f"cn-{i}", note) for i in invoices)
    )
    assert [r.status_code for r in notes] == [201] * 4, [r.text for r in notes]
    assert len({r.json()["credit_notes"][0]["number"] for r in notes}) == 4

    # Opening balances, beside bills and invoices recorded at the same moment.
    url = f"portfolio/companies/{owner.tenant_id}/opening-balances"
    got = await asyncio.gather(
        *(
            post(
                url,
                f"ob-{n}",
                {
                    "asOf": "2026-04-01",
                    "customers": [{"name": f"Customer {n}", "amount": "500"}],
                    "suppliers": [{"name": f"Supplier {n}", "amount": "200"}],
                },
            )
            for n in range(3)
        ),
        post("finance/bills", "beside", bill),
        post("finance/invoices", "beside", INVOICE),
    )
    assert [r.status_code for r in got] == [201] * 5, [r.text for r in got]


async def test_saves_of_the_same_items_at_once_all_succeed(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """Every operations save takes its locks in one order, whatever order the items are typed in."""
    owner = await signup(client, mailbox)
    keys = [f"itm-{n}" for n in range(8)]
    sent = 0

    async def post(path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        nonlocal sent
        sent += 1
        headers = {**owner.headers, "Idempotency-Key": f"mixed-{sent}"}
        return await client.post(f"/v1/operations/{path}", headers=headers, json=body)

    async def made(path: str, body: dict[str, Any]) -> dict[str, Any]:
        got = await post(path, body)
        assert got.status_code in (200, 201), got.text
        return dict(got.json())

    def dispatch(order: list[str]) -> dict[str, Any]:
        lines = [{"item_key": key, "qty": 1, "rate_paise": 100} for key in order]
        return {"location_id": 2, "customer": "Metro Value Mart", "lines": lines}

    def purchase(order: list[str]) -> dict[str, Any]:
        lines = [{"item_key": key, "qty": 5, "rate_paise": 100} for key in order]
        return {"key": f"po-{sent}-{order[0]}", "vendor": "Packers", "location_id": 2} | {
            "lines": lines
        }

    def transfer(key: str) -> dict[str, Any]:
        route = {"from_location_id": 2, "to_location_id": 3, "transporter": "Blue Dart"}
        return {"item_key": key, "qty": 1, **route}

    # Two imports of the same items at once, typed the other way round: one is taken.
    movement = {"location_id": 2, "qty": 5000, "reason": "Opening", "booked_on": "2026-10-01"}
    imports = [
        {
            "items": [{**BOX, "key": key, "sku": key} for key in order],
            "batches": [],
            "movements": [{"key": f"mv-{key}", "item_key": key, **movement} for key in order],
        }
        for order in (keys, keys[::-1])
    ]
    got = await asyncio.gather(*(post("import", body) for body in imports))
    assert sorted(r.status_code for r in got) == [201, 409], [r.text for r in got]
    count = {"location_id": 2, "lines": [{"item_key": key, "counted": 4000} for key in keys]}

    for _ in range(10):
        booked = await made("dispatches", dispatch(keys))
        backs = [
            await made(
                "returns",
                {"dispatch_id": int(booked["id"]), "item_key": key, "qty": 1, "reason": "Crushed"},
            )
            for key in (keys[0], keys[-1])
        ]
        moved = await made("transfers", transfer(keys[-1]))
        order = await made("purchase-orders", purchase(keys))
        receipts = [{"item_key": key, "qty": 1} for key in reversed(keys)]
        got = await asyncio.gather(
            post("dispatches", dispatch(keys)),
            post("purchase-orders", purchase(keys[::-1])),
            post(f"purchase-orders/{order['id']}/receive", {"receipts": receipts}),
            post("counts", count),
            post("dispatches", dispatch(keys[::-1])),
            post("purchase-orders", purchase(keys[1:] + keys[:1])),
            post("transfers", transfer(keys[0])),
            post(f"transfers/{moved['id']}/receive"),
            *(post(f"returns/{back['id']}/inspect", {"condition": "good"}) for back in backs),
            return_exceptions=True,
        )
        failed = [r for r in got if isinstance(r, BaseException) or r.is_error]
        assert not failed, failed
