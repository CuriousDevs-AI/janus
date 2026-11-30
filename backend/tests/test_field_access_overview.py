"""Field-level security on the Business Overview and the Portfolio: a role with Deal value hidden
gets the counts but no won value or pipeline in rupees, the Owner still gets them, and one person's
figures never reach another through the Portfolio's cache. With Lead score hidden, "best leads to
call" is ordered by the next follow-up instead of the score, and says so."""

from datetime import date, timedelta
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

H = dict[str, str]
MONEY = ("45000", "45,000", "9000", "9,000", "54000", "54,000", "4.5", "45.0")


async def _lead(client: httpx.AsyncClient, who: H, name: str, phone: str) -> str:
    made = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": f"{name}-{phone}"},
        json={"name": name, "phone": phone},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _deal(client: httpx.AsyncClient, who: H, lead: str, amount: str, stage: str) -> None:
    made = await client.post(
        f"/v1/leads/{lead}/deal",
        headers=who,
        json={
            "name": f"Order {lead}",
            "amount": amount,
            "stage": stage,
            "expectedCloseAt": date.today().isoformat(),
        },
    )
    assert made.status_code == 200, made.text


async def _set(
    client: httpx.AsyncClient, owner: Account, role: str, fields: dict[str, str]
) -> None:
    listed = (await client.get("/v1/field-access", headers=owner.headers)).json()
    role_id = next(r["id"] for r in listed["roles"] if r["name"] == role)
    saved = await client.put(
        f"/v1/field-access/{role_id}", headers=owner.headers, json={"fields": fields}
    )
    assert saved.status_code == 200, saved.text


def _no_money(body: str) -> None:
    for figure in MONEY:
        assert figure not in body, f"{figure} leaked: {body[:600]}"


async def _summary(client: httpx.AsyncClient, who: H) -> dict[str, Any]:
    got = await client.get("/v1/portfolio/summary", headers=who)
    assert got.status_code == 200, got.text
    return dict(got.json()["companies"][0])


async def test_hidden_deal_value_leaves_overview_and_portfolio_without_deal_money(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    await _deal(
        client,
        owner.headers,
        await _lead(client, owner.headers, "Asha", "9876543210"),
        "45000.00",
        "won",
    )
    await _deal(
        client,
        owner.headers,
        await _lead(client, owner.headers, "Bina", "9876501234"),
        "9000.00",
        "proposal",
    )
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "ops@example.com", "operations_manager")
    )

    # Before any rule the manager sees deal value, and the summary is now kept for them.
    before = await _summary(client, manager)
    assert before["dealValueHidden"] is False
    assert before["crm"]["pipelineValue"] == "9000.00"

    await _set(client, owner, "operations_manager", {"amount": "hidden"})

    # The rule is a change to the company: the kept summary is dropped, not served again.
    seen = await client.get("/v1/portfolio/summary", headers=manager)
    company = seen.json()["companies"][0]
    assert company["dealValueHidden"] is True
    assert company["crm"]["pipelineValue"] is None and company["crm"]["wonValue"] is None
    assert company["crm"]["openDeals"] == 1 and company["crm"]["wonDeals"] == 1
    assert company["period"]["current"]["wonValue"] is None
    assert company["period"]["current"]["wonDeals"] == 1
    if company.get("sales"):
        assert company["sales"]["current"]["wonValue"] is None
        assert company["sales"]["current"]["avgDealSize"] is None
    assert all(rep["wonValue"] is None for rep in company["reps"])
    _no_money(seen.text)

    # The Owner, asking right after, gets their own figures, not the manager's kept ones; and the
    # manager, asking after the Owner, still gets none.
    mine = await _summary(client, owner.headers)
    assert mine["dealValueHidden"] is False
    assert mine["crm"]["pipelineValue"] == "9000.00"
    assert mine["crm"]["wonValue"] == "45000.00"
    assert (await _summary(client, manager))["crm"]["pipelineValue"] is None
    business = await client.get("/v1/portfolio/summary?company=current", headers=manager)
    assert business.status_code == 200, business.text
    _no_money(business.text)

    # Month by month: deals counted, not valued.
    trends = await client.get("/v1/portfolio/trends?unit=month&count=2", headers=manager)
    assert trends.status_code == 200, trends.text
    line = trends.json()["companies"][0]
    assert line["dealValueHidden"] is True
    assert all(point["wonValue"] is None for point in line["points"])
    assert sum(point["wonDeals"] for point in line["points"]) == 1
    owners = await client.get("/v1/portfolio/trends?unit=month&count=2", headers=owner.headers)
    assert owners.json()["companies"][0]["dealValueHidden"] is False
    assert any(
        p["wonValue"] == "45000" or p["wonValue"] == "45000.00"
        for p in owners.json()["companies"][0]["points"]
    )

    # Business Overview's CRM line.
    overview = await client.get("/v1/business/reports/summary", headers=manager)
    assert overview.status_code == 200, overview.text
    assert overview.json()["pipelineValue"] is None and overview.json()["dealValueHidden"] is True
    assert overview.json()["openDeals"] == 1
    _no_money(overview.text)
    owner_overview = await client.get("/v1/business/reports/summary", headers=owner.headers)
    assert owner_overview.json()["pipelineValue"] == "9000.00"
    assert owner_overview.json()["dealValueHidden"] is False


async def test_best_leads_fall_back_to_follow_up_order_when_score_is_hidden(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    today = date.today()
    # Asha scores highest but is called last; Bina scores lowest and is called first.
    plan = {
        "Asha": ("9876543210", 90, today + timedelta(days=10)),
        "Bina": ("9876501234", 10, today + timedelta(days=1)),
        "Chetan": ("9876512345", 50, None),
    }
    ids = {name: await _lead(client, rep, name, phone) for name, (phone, _, _) in plan.items()}
    async with admin_engine.begin() as db:
        for name, (_, score, follow_up) in plan.items():
            row = (
                await db.execute(
                    text("SELECT tenant_id FROM leads WHERE id = :i"), {"i": int(ids[name])}
                )
            ).one()
            await db.execute(
                text(
                    "INSERT INTO crm_lead_scores (tenant_id, lead_id, score) VALUES (:t, :l, :s)"
                    " ON CONFLICT (tenant_id, lead_id) DO UPDATE SET score = :s"
                ),
                {"t": row.tenant_id, "l": int(ids[name]), "s": score},
            )
            await db.execute(
                text("UPDATE leads SET next_follow_up_on = :d WHERE id = :i"),
                {"d": follow_up, "i": int(ids[name])},
            )

    async def best(who: H) -> tuple[str, list[str]]:
        got = await client.post(
            "/v1/crm/analytics/assistant", headers=who, json={"question": "best leads to call"}
        )
        assert got.status_code == 200, got.text
        body = got.json()
        assert body["intent"] == "top_leads", body
        return body["answer"], [item["label"] for item in body["items"]]

    answer, order = await best(rep)
    assert "by lead score" in answer
    assert [name for name in order if name in plan] == ["Asha", "Chetan", "Bina"]

    await _set(client, owner, "agent", {"score": "hidden"})

    answer, order = await best(rep)
    assert "lead score is hidden for your role" in answer
    assert "by next follow-up" in answer
    assert [name for name in order if name in plan] == ["Bina", "Asha", "Chetan"]

    # The Owner still sees them by score.
    answer, order = await best(owner.headers)
    assert "by lead score" in answer
    assert [name for name in order if name in plan] == ["Asha", "Chetan", "Bina"]


async def test_portfolio_ai_reports_count_deals_without_value_when_it_is_hidden(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    asha = await _lead(client, owner.headers, "Asha", "9876543210")
    await _deal(client, owner.headers, asha, "45000.00", "won")
    bina = await _lead(client, owner.headers, "Bina", "9876501234")
    await _deal(client, owner.headers, bina, "9000.00", "proposal")
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "ops@example.com", "operations_manager")
    )
    await _set(client, owner, "operations_manager", {"amount": "hidden"})

    async def ask(who: H, question: str) -> dict[str, Any]:
        got = await client.post(
            "/v1/portfolio/intelligence/report", headers=who, json={"question": question}
        )
        assert got.status_code == 200, got.text
        return dict(got.json())

    # Sales by workspace: deals counted, no won or open value, and it says why.
    spaces = await ask(manager, "sales by workspace this month")
    report = spaces["report"]
    assert report["kind"] == "sales_by_workspace"
    keys = {c["key"] for c in report["columns"]}
    assert "won_value" not in keys and "open_value" not in keys and "won" in keys
    assert sum(r["won"] for r in report["rows"]) == 1
    assert report["chart"] is None or report["chart"]["y"] != "won_value"
    assert "hidden for your role" in spaces["text"]
    _no_money(str(spaces))

    # Pipeline by stage from the CRM: open deals counted, not valued.
    stages = await ask(manager, "pipeline by stage")
    assert all(c["type"] != "money" for c in stages["report"]["columns"])
    assert "hidden for your role" in stages["text"]
    _no_money(str(stages))

    # The Owner still gets the money.
    mine = await ask(owner.headers, "sales by workspace this month")
    assert "won_value" in {c["key"] for c in mine["report"]["columns"]}
    assert sum(r["won_value"] or 0 for r in mine["report"]["rows"]) == 45000
