# ruff: noqa: F811  (the shared `company` fixture is imported, then used by name)
"""Sales Analytics, second pass: the sentences on what changed, this month against its target,
trend lines for every headline figure, contacts that were never logged, and deals at a stage
their pipeline does not have. Every figure is checked against the records it names."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.test_crm_analytics import NOV, _drill, _get, company  # noqa: F401


async def _sql(admin: AsyncEngine, statement: str, **values: Any) -> list[Any]:
    async with admin.begin() as db:
        result = await db.execute(text(statement), values)
        return list(result.all()) if result.returns_rows else []


async def _new_lead(
    client: httpx.AsyncClient,
    company: dict[str, Any],
    admin: AsyncEngine,
    key: str,
    owner: str,
) -> int:
    """A fresh lead (no deal yet) owned by one of the company's people."""
    made = await client.post(
        "/v1/leads",
        headers={**company["owner"].headers, "Idempotency-Key": key},
        json={"name": f"Buyer {key}", "phone": f"98{abs(hash(key)) % 10**8:08d}"},
    )
    assert made.status_code in (200, 201), made.text
    lead = int(made.json()["id"])
    await _sql(
        admin, "UPDATE leads SET owner_id = :o WHERE id = :l", o=company["people"][owner], l=lead
    )
    return lead


async def test_leads_marked_contacted_without_a_record_are_counted_and_listed(
    client: httpx.AsyncClient, company: dict[str, Any], admin_engine: AsyncEngine
) -> None:
    owner = company["owner"]
    # L4 is moved to Contacted by hand, with no call, chat or email recorded.
    await _sql(
        admin_engine, "UPDATE leads SET stage = 'contacted' WHERE id = :l", l=company["leads"]["L4"]
    )
    summary = (await _get(client, owner, f"summary?{NOV}"))["current"]
    total, rows = await _drill(client, owner, f"metric=contacted_unlogged&{NOV}")
    assert summary["contactedUnlogged"] == total == 1
    assert [int(r["id"]) for r in rows] == [company["leads"]["L4"]]
    assert summary["notContacted"] == 2  # L4 is no longer New
    if rows:
        found = await _sql(
            admin_engine,
            "SELECT count(*) FROM leads WHERE id = ANY(:ids) AND first_touched_at IS NULL",
            ids=[int(r["id"]) for r in rows],
        )
        assert found[0][0] == total
    # Every lead the funnel calls contacted is either touched or in this list.
    funnel = {s["key"]: s["count"] for s in (await _get(client, owner, f"funnel?{NOV}"))["steps"]}
    touched = await _sql(
        admin_engine,
        "SELECT count(*) FROM leads WHERE tenant_id = :t AND first_touched_at IS NOT NULL"
        " AND created_at >= '2025-11-01 00:00+05:30' AND created_at < '2025-12-01 00:00+05:30'",
        t=owner.tenant_id,
    )
    assert funnel["contacted"] == touched[0][0] + total


async def test_every_headline_figure_has_a_trend_and_ratios_leave_gaps(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    owner = company["owner"]
    current = (await _get(client, owner, f"summary?{NOV}"))["current"]

    async def month(metric: str) -> str | None:
        data = await _get(client, owner, f"trend?{NOV}&metric={metric}&bucket=month&cmp=none")
        assert len(data["points"]) == 1
        return data["points"][0]["value"]

    # One bucket covering the whole period says what the headline figure says.
    assert await month("leads") == str(current["leadsIn"])
    assert await month("won_deals") == str(current["dealsWon"])
    assert Decimal(await month("won_value") or "0") == Decimal(current["wonValue"])
    assert float(await month("win_rate") or "nan") == current["winRate"]
    assert Decimal(await month("avg_deal") or "0") == Decimal(current["avgDeal"])
    assert float(await month("cycle") or "nan") == current["cycleMedianDays"]
    contacted = await month("contacted_fast")
    assert (float(contacted) if contacted is not None else None) == current["contactedFastPct"]

    # By day, a day with no deal closed has no win rate at all, not 0%.
    daily = await _get(client, owner, f"trend?{NOV}&metric=win_rate&bucket=day&cmp=none")
    values = [p["value"] for p in daily["points"]]
    assert len(values) == 30 and None in values
    closed_days = [v for v in values if v is not None]
    assert closed_days and all(0 <= float(v) <= 100 for v in closed_days)


async def test_this_month_against_its_target(
    client: httpx.AsyncClient, company: dict[str, Any], admin_engine: AsyncEngine
) -> None:
    owner, ra = company["owner"], company["ra"]
    won_lead = await _new_lead(client, company, admin_engine, "month-won", "ra")
    open_lead = await _new_lead(client, company, admin_engine, "month-open", "ra")
    await _sql(
        admin_engine,
        "INSERT INTO deals (tenant_id, crm_id, lead_id, name, amount, stage, won_at, closed_at,"
        " owner_id, version, lost_reason) SELECT tenant_id, crm_id, id, 'Won this month', 30000,"
        " 'won', now(), now(), owner_id, 1, '' FROM leads WHERE id = :l",
        l=won_lead,
    )
    await _sql(
        admin_engine,
        "INSERT INTO deals (tenant_id, crm_id, lead_id, name, amount, stage, expected_close_at,"
        " owner_id, version, lost_reason) SELECT tenant_id, crm_id, id, 'Closing soon', 80000,"
        " 'negotiation', (now() AT TIME ZONE 'Asia/Kolkata')::date, owner_id, 1, ''"
        " FROM leads WHERE id = :l",
        l=open_lead,
    )
    before = await _get(client, owner, "target")
    assert before["target"] is None and before["targetOf"] == "" and before["pctOfTarget"] is None
    today = date.fromisoformat(before["today"])
    made = await client.post(
        "/v1/targets",
        headers=owner.headers,
        json={"period": today.strftime("%Y-%m"), "targetAmount": "100000", "ownerId": None},
    )
    assert made.status_code == 201, made.text

    t = await _get(client, owner, "target")
    assert (t["monthStart"], t["today"]) == (today.replace(day=1).isoformat(), today.isoformat())
    assert (t["won"], t["wonDeals"]) == ("30000.00", 1)
    assert (t["target"], t["targetOf"], t["pctOfTarget"]) == ("100000.00", "company", 30.0)
    gone, total = t["daysGone"], t["daysTotal"]
    assert gone == today.day
    # No straight line from one early deal: the pace is projected from the month's 7th day.
    if gone < 7:
        assert (t["onTrack"], t["onTrackPct"]) == (None, None)
    else:
        on_track = (Decimal(30000) / gone * total).quantize(Decimal("0.01"), ROUND_HALF_UP)
        assert Decimal(t["onTrack"]) == on_track
    needed = (Decimal(70000) / (total - gone + 1)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    assert Decimal(t["neededPerDay"]) == needed
    # Negotiation is 75% in the default pipeline.
    assert (t["closingDeals"], t["closingValue"], t["closingWeighted"]) == (
        1,
        "80000.00",
        "60000.00",
    )
    closing, _ = await _drill(client, owner, "metric=closing")
    assert closing == 1

    # Ravi sees his own month; the company target is not his, and he has none.
    mine = await _get(client, ra, "target")
    assert (mine["won"], mine["target"], mine["targetOf"]) == ("30000.00", None, "")


async def test_what_changed_puts_what_needs_attention_first(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    owner = company["owner"]
    found = await _get(client, owner, f"highlights?{NOV}")
    assert 0 < len(found) <= 5
    tones = [h["tone"] for h in found]
    assert tones == sorted(tones, key=["bad", "good", "info"].index)
    texts = " | ".join(h["text"] for h in found)
    assert "waiting for a reply on chat right now" in texts
    assert "waited over a day without any contact" in texts
    # Each sentence opens records, and there are as many as it says.
    for h in found:
        if not h["metric"]:
            continue
        bucket = f"&bucket={h['bucket']}" if h["bucket"] else ""
        total, _ = await _drill(client, owner, f"metric={h['metric']}{bucket}&{NOV}")
        assert total > 0, h
        first = h["text"].split()[0]
        if first.isdigit() and h["metric"] not in ("funnel", "stage"):
            assert int(first) == total, h

    # A rep's sentences cover only their own work.
    rep = await _get(client, company["ra"], f"highlights?{NOV}")
    assert all("customer" not in h["text"] or h["metric"] == "waiting_now" for h in rep)


async def test_a_deal_at_a_stage_the_pipeline_lacks_is_flagged(
    client: httpx.AsyncClient, company: dict[str, Any], admin_engine: AsyncEngine
) -> None:
    owner = company["owner"]
    await _sql(
        admin_engine,
        "INSERT INTO deals (tenant_id, crm_id, lead_id, name, amount, stage, owner_id, version,"
        " lost_reason) SELECT tenant_id, crm_id, id, 'Old stage', 575000, 'contacted', owner_id,"
        " 1, '' FROM leads WHERE id = :l",
        l=await _new_lead(client, company, admin_engine, "old-stage", "ra"),
    )
    stages = {s["stage"]: s for s in (await _get(client, owner, f"pipeline?{NOV}"))["stages"]}
    odd = stages["contacted"]
    assert (odd["inPipeline"], odd["weighted"], odd["deals"]) == (False, "0.00", 1)
    assert all(s["inPipeline"] for k, s in stages.items() if k != "contacted")
    assert list(stages)[-1] == "contacted"  # after every real stage
