"""The report builder (CRM & Sales → Reports): figures worked out right, periods in India's
financial year, each viewer sees only their own slice, companies never see each other, and
scheduled reports reach each recipient as their own role sees it."""

import os
from datetime import date

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from janus_api.core.reports import named
from janus_api.crm import report_builder as rb
from janus_api.crm.report_builder_mail import run_once as builder_report_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

RUN = "/v1/crm/report-builder/run"


async def _lead(
    client: httpx.AsyncClient, headers: dict[str, str], name: str, n: int, source: str = "manual"
) -> str:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": f"rb-{name}-{n}"},
        json={"name": name, "phone": f"98{n:08d}", "source": source},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _deal(
    client: httpx.AsyncClient, headers: dict[str, str], lead: str, amount: str, stage: str
) -> str:
    made = await client.post(
        f"/v1/leads/{lead}/deal",
        headers=headers,
        json={"name": f"Deal {lead}", "amount": amount, "stage": stage},
    )
    assert made.status_code == 200, made.text
    return str(made.json()["id"])


async def _run(client: httpx.AsyncClient, headers: dict[str, str], **spec: object) -> dict:
    response = await client.post(RUN, headers=headers, json={"spec": spec})
    assert response.status_code == 200, response.text
    return response.json()


def test_financial_year_and_quarter_periods_follow_india() -> None:
    today = date(2026, 11, 30)
    this_fy = rb.period_for("this_fy", today)
    assert (this_fy.start, this_fy.end) == (date(2026, 4, 1), today)
    last_fy = rb.period_for("last_fy", today)
    assert (last_fy.start, last_fy.end) == (date(2025, 4, 1), date(2026, 3, 31))
    assert "FY 2025-26" in last_fy.label
    # In February the financial year still started last April.
    feb = rb.period_for("this_fy", date(2027, 2, 10))
    assert feb.start == date(2026, 4, 1)
    last_q = rb.period_for("last_quarter", today)
    assert (last_q.start, last_q.end) == (date(2026, 7, 1), date(2026, 9, 30))
    this_q = rb.period_for("this_quarter", date(2027, 1, 5))
    assert this_q.start == date(2027, 1, 1)
    assert rb.period_for("all", today) is None
    assert rb.period_for("last_30_days", today).start == date(2026, 11, 1)
    # A company whose year starts in January.
    assert rb.period_for("this_fy", today, "01-01").start == date(2026, 1, 1)
    assert named("this_month", today).start == date(2026, 11, 1)
    lk = rb.Lookups(today, "Asia/Kolkata", "04-01", {}, {}, [], {}, None)  # type: ignore[arg-type]
    assert rb._bucket_label(date(2026, 5, 1), "quarter", lk) == "Q1 FY 2026-27"
    assert rb._bucket_label(date(2027, 2, 1), "quarter", lk) == "Q4 FY 2026-27"
    assert rb._bucket_label(date(2026, 3, 31), "fy", lk) == "FY 2025-26"


async def test_sums_averages_and_groups_are_worked_out_over_every_record(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    amounts = [("1000.00", "new"), ("3000.00", "new"), ("5000.00", "proposal"), ("11000.50", "won")]
    for n, (amount, stage) in enumerate(amounts):
        lead = await _lead(client, h, f"Buyer {n}", n)
        await _deal(client, h, lead, amount, stage)

    by_stage = await _run(
        client,
        h,
        source="deals",
        groupBy=["stage"],
        chart="funnel",
        summaries=[
            {"fn": "count"},
            {"fn": "sum", "field": "amount"},
            {"fn": "avg", "field": "amount"},
            {"fn": "min", "field": "amount"},
            {"fn": "max", "field": "amount"},
        ],
    )
    report = by_stage["report"]
    rows = {r["g0"]: r for r in report["rows"]}
    assert rows["New"]["count"] == 2 and rows["New"]["sum_amount"] == 4000
    assert rows["New"]["avg_amount"] == 2000 and rows["New"]["min_amount"] == 1000
    assert rows["New"]["max_amount"] == 3000
    # Pipeline order, and the funnel's "this stage or later".
    assert [r["g0"] for r in report["rows"]] == ["New", "Proposal", "Won"]
    assert [r["reached"] for r in report["rows"]] == [4, 2, 1]
    totals = report["totals"]
    assert totals["count"] == 4 and totals["sum_amount"] == 20000.5
    # The total average is over every deal, not an average of the stages' averages.
    assert totals["avg_amount"] == 5000.12  # 20000.50 / 4, to the paisa
    assert report["chart"]["type"] == "funnel"
    assert by_stage["matched"] == 4

    # A list keeps its rows and adds up every matching record; filters are bound values.
    listed = await _run(
        client,
        h,
        source="deals",
        columns=["name", "amount", "stage"],
        filters=[{"field": "amount", "op": "gte", "value": "3000"}],
        sort={"key": "amount", "desc": True},
    )
    assert [r["amount"] for r in listed["report"]["rows"]] == [11000.5, 5000, 3000]
    assert listed["report"]["totals"]["amount"] == 19000.5
    assert listed["report"]["rows"][0]["_href"].startswith("/deals/")

    # Group by a date in financial years: the boundary is midnight in India, not UTC.
    async with admin_engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE deals SET created_at = CASE WHEN amount < 2000"
                " THEN timestamptz '2026-03-31 23:30:00+05:30'"
                " ELSE timestamptz '2026-04-01 00:30:00+05:30' END"
            )
        )
    by_fy = await _run(
        client,
        h,
        source="deals",
        groupBy=["created_at:fy"],
        summaries=[{"fn": "count"}],
        chart="bar",
    )
    assert [(r["g0"], r["count"]) for r in by_fy["report"]["rows"]] == [
        ("FY 2025-26", 1),
        ("FY 2026-27", 3),
    ]
    # Two groupings drawn as bars: a row per stage, a column per owner.
    pivot = await _run(
        client,
        h,
        source="deals",
        groupBy=["stage", "owner"],
        summaries=[{"fn": "sum", "field": "amount"}],
        chart="bar",
    )
    assert pivot["report"]["columns"][1]["label"] == "Owner"
    assert pivot["report"]["totals"]["v0"] == 20000.5

    # Only whitelisted fields and operators; nothing else reaches the database.
    for bad in (
        {"source": "deals", "columns": ["amount; DROP TABLE deals"]},
        {"source": "deals", "columns": ["password"]},
        {"source": "deals", "filters": [{"field": "stage", "op": "gt", "value": "x"}]},
        {"source": "deals", "groupBy": ["amount"]},
        {"source": "deals", "chart": "pie"},
        {"source": "deals", "sql": "SELECT 1"},
    ):
        response = await client.post(RUN, headers=h, json={"spec": bad})
        assert response.status_code == 422, (bad, response.text)


async def test_each_viewer_sees_only_their_records_and_companies_stay_apart(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    for n in range(3):
        await _lead(client, owner.headers, f"Owner lead {n}", n, "website")
    for n in range(2):
        await _lead(client, agent, f"Rep lead {n}", 10 + n, "referral")

    spec = {"source": "leads", "groupBy": ["source"], "summaries": [{"fn": "count"}]}
    seen_by_owner = await _run(client, owner.headers, **spec)
    seen_by_rep = await _run(client, agent, **spec)
    assert seen_by_owner["report"]["totals"]["count"] == 5
    assert {r["g0"]: r["count"] for r in seen_by_rep["report"]["rows"]} == {"Manual": 2}
    assert "Only records your role lets you see" in seen_by_rep["report"]["note"]
    # Filtering on someone else does not reveal their records.
    other = await _run(
        client,
        agent,
        source="leads",
        filters=[{"field": "owner", "op": "is", "value": [str(owner.user_id)]}],
    )
    assert other["matched"] == 0

    # A report shared with the company is the same definition, worked out for each viewer.
    saved = await client.post(
        "/v1/crm/report-builder/reports",
        headers=owner.headers,
        json={
            "name": "Leads by source",
            "folder": "Marketing",
            "visibility": "private",
            "spec": spec,
        },
    )
    assert saved.status_code == 201, saved.text
    rid = saved.json()["id"]
    assert (
        await client.get(f"/v1/crm/report-builder/reports/{rid}", headers=agent)
    ).status_code == 404
    shared = await client.put(
        f"/v1/crm/report-builder/reports/{rid}",
        headers=owner.headers,
        json={
            "name": "Leads by source",
            "folder": "Marketing",
            "visibility": "company",
            "spec": spec,
        },
    )
    assert shared.status_code == 200, shared.text
    ran = (await client.get(f"/v1/crm/report-builder/reports/{rid}/run", headers=agent)).json()
    assert ran["report"]["totals"]["count"] == 2 and ran["report"]["title"] == "Leads by source"
    listed = (await client.get("/v1/crm/report-builder/reports", headers=agent)).json()
    assert [(r["name"], r["canEdit"]) for r in listed] == [("Leads by source", False)]
    refused = await client.delete(f"/v1/crm/report-builder/reports/{rid}", headers=agent)
    assert refused.status_code == 403
    copy = await client.post(f"/v1/crm/report-builder/reports/{rid}/duplicate", headers=agent)
    assert copy.status_code == 201 and copy.json()["visibility"] == "private"
    assert copy.json()["mine"] is True
    pinned = await client.put(
        f"/v1/crm/report-builder/reports/{rid}/pin", headers=agent, json={"pinned": True}
    )
    assert pinned.json()["pinned"] is True
    pins = (await client.get("/v1/crm/report-builder/reports?pinned=true", headers=agent)).json()
    assert [p["id"] for p in pins] == [rid]

    # Another company sees none of it.
    mailbox.messages.clear()
    other_co = await signup(client, mailbox, "owner@another.example")
    await _lead(client, other_co.headers, "Their lead", 50)
    theirs = await _run(client, other_co.headers, **spec)
    assert theirs["report"]["totals"]["count"] == 1
    assert (
        await client.get("/v1/crm/report-builder/reports", headers=other_co.headers)
    ).json() == []
    for path in (
        f"/v1/crm/report-builder/reports/{rid}",
        f"/v1/crm/report-builder/reports/{rid}/run",
    ):
        assert (await client.get(path, headers=other_co.headers)).status_code == 404

    audit = (await client.get("/v1/audit/events?area=sales", headers=owner.headers)).json()
    assert "crm.report.saved" in str(audit) or "Saved a report" in str(audit)


async def test_scheduled_reports_reach_each_person_as_their_role_sees_it(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    rep_id = int((await client.get("/v1/me", headers=agent)).json()["user"]["id"])
    for n in range(3):
        await _lead(client, owner.headers, f"Owner lead {n}", n)
    await _lead(client, agent, "Rep lead", 20)

    saved = await client.post(
        "/v1/crm/report-builder/reports",
        headers=owner.headers,
        json={
            "name": "Leads by owner",
            "visibility": "company",
            "spec": {"source": "leads", "groupBy": ["owner"], "summaries": [{"fn": "count"}]},
        },
    )
    rid = saved.json()["id"]
    outsider = await client.put(
        f"/v1/crm/report-builder/reports/{rid}/schedule",
        headers=owner.headers,
        json={"frequency": "weekly", "recipients": [999999]},
    )
    assert outsider.status_code == 422
    scheduled = await client.put(
        f"/v1/crm/report-builder/reports/{rid}/schedule",
        headers=owner.headers,
        json={"frequency": "weekly", "recipients": [owner.user_id, rep_id]},
    )
    assert scheduled.status_code == 200, scheduled.text
    assert scheduled.json()["schedule"]["frequency"] == "weekly"
    # Not due yet: nothing is sent.
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        mailbox.messages.clear()
        assert not await builder_report_once(factory)
        async with admin_engine.begin() as connection:
            await connection.execute(
                text("UPDATE crm_reports SET next_due_at = now() - interval '1 minute'")
            )
        assert await builder_report_once(factory)
        assert not await builder_report_once(factory)
    finally:
        await engine.dispose()
    sent = {to: body for to, _, body in mailbox.messages}
    assert set(sent) == {"owner@example.com", "rep@example.com"}
    assert "Total · Count: 4" in sent["owner@example.com"]
    # The rep's copy counts only the rep's own lead.
    assert "Total · Count: 1" in sent["rep@example.com"]
    assert f"/reports?report={rid}" in sent["rep@example.com"]
    after = await client.get(f"/v1/crm/report-builder/reports/{rid}", headers=owner.headers)
    schedule = after.json()["schedule"]
    assert schedule["lastSentAt"] is not None and schedule["lastProblem"] is None
    stopped = await client.put(
        f"/v1/crm/report-builder/reports/{rid}/schedule",
        headers=owner.headers,
        json={"frequency": None},
    )
    assert stopped.json()["schedule"] is None


async def test_a_chat_report_opens_as_a_builder_report(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    opened = await client.post(
        "/v1/crm/report-builder/from-chat",
        headers=owner.headers,
        json={"kind": "leads_by_source", "period": None},
    )
    assert opened.status_code == 200, opened.text
    spec = opened.json()["spec"]
    assert spec["source"] == "leads" and spec["groupBy"] == ["source"]
    assert (await client.post(RUN, headers=owner.headers, json={"spec": spec})).status_code == 200
    missing = await client.post(
        "/v1/crm/report-builder/from-chat",
        headers=owner.headers,
        json={"kind": "followups_by_person"},
    )
    assert missing.status_code == 404


async def test_every_source_field_and_grouping_runs(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "Asha Traders", 1)
    await _deal(client, owner.headers, lead, "2500.00", "new")
    catalog = (await client.get("/v1/crm/report-builder/catalog", headers=owner.headers)).json()
    assert set(catalog["sources"]) == {
        "leads",
        "deals",
        "customers",
        "activities",
        "quotes",
        "calls",
    }
    assert catalog["presets"]["this_fy"] == "This financial year"
    for source, fields in catalog["fields"].items():
        keys = [f["key"] for f in fields]
        listed = await _run(
            client, owner.headers, source=source, columns=keys, dateRange={"preset": "this_fy"}
        )
        assert listed["report"]["columns"], source
        for f in fields:
            await _run(
                client,
                owner.headers,
                source=source,
                columns=keys[:2],
                sort={"key": f["key"], "desc": True},
            )
            if f["groupable"]:
                key = f["key"] + (":quarter" if f["type"] in ("date", "datetime") else "")
                await _run(client, owner.headers, source=source, groupBy=[key])
    by_owner = await _run(
        client, owner.headers, source="leads", columns=["name", "owner"], sort={"key": "owner"}
    )
    assert by_owner["report"]["rows"][0]["owner"] == "Owner"


async def test_a_field_hidden_from_a_role_never_shows_in_its_reports(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, rep, "Hidden Value", 77)
    await _deal(client, rep, lead, "45000.00", "new")
    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    agent = next(r["id"] for r in roles if r["name"] == "agent")
    saved = await client.put(
        f"/v1/field-access/{agent}", headers=owner.headers, json={"fields": {"amount": "hidden"}}
    )
    assert saved.status_code == 200, saved.text

    catalog = (await client.get("/v1/crm/report-builder/catalog", headers=rep)).json()
    assert "amount" not in [f["key"] for f in catalog["fields"]["deals"]]
    assert "total" not in [f["key"] for f in catalog["fields"]["quotes"]]
    listed = await _run(client, rep, source="deals", columns=["name", "amount", "stage"])
    assert "amount" not in [c["key"] for c in listed["report"]["columns"]]
    assert "45000" not in str(listed["report"]["rows"])
    refused = await client.post(
        RUN,
        headers=rep,
        json={"spec": {"source": "deals", "summaries": [{"fn": "sum", "field": "amount"}]}},
    )
    assert refused.status_code in (403, 422), refused.text
    # The owner still sees it.
    mine = await _run(client, owner.headers, source="deals", columns=["name", "amount"])
    assert "amount" in [c["key"] for c in mine["report"]["columns"]]
