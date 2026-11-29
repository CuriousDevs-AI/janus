"""Knowledge by workspace: each source belongs to one workspace or the whole company. People read
and search the knowledge of the workspaces they can open, AI in a workspace answers from that
workspace and the company-wide only, and each workspace's managers manage its knowledge."""

from typing import Any

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def _add(
    client: httpx.AsyncClient, headers: dict[str, str], area: str, name: str, body: str
) -> httpx.Response:
    return await client.post(
        "/v1/knowledge/sources/text",
        headers=headers,
        json={"name": name, "body": body, "area": area},
    )


async def _names(client: httpx.AsyncClient, headers: dict[str, str], query: str = "") -> list[str]:
    got = await client.get(f"/v1/knowledge/sources{query}", headers=headers)
    assert got.status_code == 200, got.text
    return sorted(s["name"] for s in got.json()["sources"])


async def _search(
    client: httpx.AsyncClient, headers: dict[str, str], q: str, area: str | None = None
) -> list[str]:
    body: dict[str, Any] = {"q": q} | ({"area": area} if area else {})
    got = await client.post("/v1/knowledge/search", headers=headers, json=body)
    assert got.status_code == 200, got.text
    return sorted({h["sourceName"] for h in got.json()["hits"]})


async def test_each_workspace_sees_its_own_knowledge_and_the_company_wide(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    boss = await accept_new(
        client, await invite(client, mailbox, owner, "boss@example.com", "manager")
    )
    o = owner.headers
    for area, name, body in (
        ("company", "Office timings", "Our office is open 10 am to 7 pm, Monday to Saturday."),
        ("crm-sales", "Chair price list", "Office chair price is 4500 rupees with GST extra."),
        ("hr-people", "Leave policy", "Every employee gets 18 days of paid leave in a year."),
        ("finance-accounting", "Payment terms", "Vendors are paid within 45 days of invoice."),
    ):
        made = await _add(client, o, area, name, body)
        assert made.status_code == 201, made.text
        assert made.json()["area"] == area and made.json()["canManage"] is True

    everything = ["Chair price list", "Leave policy", "Office timings", "Payment terms"]
    assert await _names(client, o) == everything
    # A sales rep (and every member, for their own HR) cannot open Finance: its knowledge is
    # not listed, searched or shown.
    assert await _names(client, rep) == ["Chair price list", "Leave policy", "Office timings"]
    assert "Payment terms" not in await _search(client, rep, "vendors paid days invoice")
    assert "Payment terms" in await _search(client, o, "vendors paid days invoice")
    finance = (await client.get("/v1/knowledge/sources", headers=o)).json()["sources"]
    finance_id = next(s["id"] for s in finance if s["area"] == "finance-accounting")
    hidden = await client.get(f"/v1/knowledge/sources/{finance_id}", headers=rep)
    assert hidden.status_code == 404
    refused = await client.get("/v1/knowledge/sources?area=finance-accounting", headers=rep)
    assert refused.status_code == 403

    # One workspace's page: its own knowledge and the company-wide, and who may add to which.
    page = await client.get("/v1/knowledge/sources?area=hr-people", headers=o)
    assert sorted(s["name"] for s in page.json()["sources"]) == ["Leave policy", "Office timings"]
    assert [(a["id"], a["canManage"]) for a in page.json()["areas"]] == [
        ("hr-people", True),
        ("hr-private", True),  # the HR team's own knowledge, for those who see company HR
        ("company", True),
    ]
    # AI in HR answers from HR and company knowledge, never Sales.
    assert await _search(client, o, "price leave office", "hr-people") == [
        "Leave policy",
        "Office timings",
    ]
    assert await _search(client, o, "price leave office", "crm-sales") == [
        "Chair price list",
        "Office timings",
    ]

    # Managing follows the workspace: a rep manages none; a sales manager manages Sales only.
    assert (await _add(client, rep, "crm-sales", "Rep note", "Some words here.")).status_code == 403
    assert (await _add(client, boss, "crm-sales", "Discounts", "Up to 5% off.")).status_code == 201
    assert (await _add(client, boss, "hr-people", "Bonus", "Paid in March.")).status_code == 403
    holiday = await _add(client, boss, "company", "Holiday", "Closed on 26 January.")
    assert holiday.status_code == 403
    listed = (await client.get("/v1/knowledge/sources", headers=boss)).json()["sources"]
    leave = next(s for s in listed if s["name"] == "Leave policy")
    assert leave["canManage"] is False
    changed = await client.patch(
        f"/v1/knowledge/sources/{leave['id']}", headers=boss, json={"name": "Mine now"}
    )
    assert changed.status_code == 403
    # Moving a source needs both workspaces: the manager cannot push Sales knowledge into HR.
    discounts = next(s for s in listed if s["name"] == "Chair price list")
    moved = await client.patch(
        f"/v1/knowledge/sources/{discounts['id']}", headers=boss, json={"area": "hr-people"}
    )
    assert moved.status_code == 403
    moved = await client.patch(
        f"/v1/knowledge/sources/{discounts['id']}", headers=o, json={"area": "company"}
    )
    assert moved.status_code == 200 and moved.json()["areaLabel"] == "Whole company"
