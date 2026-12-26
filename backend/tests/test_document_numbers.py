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
