"""Reports in Janus Intelligence: the CRM chat's report intents come with a table (and chart)
whose every figure matches Sales Analytics for the same person and period; periods are read from
the question, Indian financial year included; the period before is there to compare; the report is
kept in the chat; "export this" acts on the last report without a model call; and a model's answer
carries the report of the figures it looked up, worked out again by Janus."""

import json
from datetime import date, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_ai import provider_transport
from tests.test_ai_actions import _said, _tool_call

LAST_MONTH = (
    "((date_trunc('month', now() AT TIME ZONE 'Asia/Kolkata') - interval '1 month')"
    " + interval '12 hours') AT TIME ZONE 'Asia/Kolkata'"
)

H = dict[str, str]


def test_a_company_loss_is_not_read_as_deals_lost() -> None:
    """A company that made a loss gets the profit answer on the page; losing deals is the CRM's
    losses by reason."""
    from janus_api.portfolio.reports import kind_of

    for question in (
        "Which company made a loss this quarter?",
        "Are we in the red?",
        "Is any company losing money?",
        "Show me the profit and loss",
    ):
        assert kind_of(question) is None, question
    assert kind_of("why are we losing deals?") == "losses"


def test_profit_by_company_is_not_answered_with_sales_by_company() -> None:
    """Janus's own chip "Compare profit across companies" gets the profit answer on the page."""
    from janus_api.portfolio.reports import kind_of

    for question in (
        "Compare profit across companies",
        "Profit by company",
        "margin by company",
        "Which company is loss-making, company-wise?",
    ):
        assert kind_of(question) is None, question
    for question in ("Sales by company", "sales across companies"):
        assert kind_of(question) == "sales_by_workspace", question


# ── Periods ──
def test_periods_are_read_from_the_question_with_the_indian_financial_year() -> None:
    from janus_api.core.reports import before, period_in

    today = date(2026, 11, 30)
    fy = period_in("won value this financial year", today)
    assert fy is not None and (fy.start, fy.end) == (date(2026, 4, 1), today)
    assert fy.label == "this financial year (FY 2026-27)"
    last_fy = period_in("sales last fy", today)
    assert last_fy is not None and (last_fy.start, last_fy.end) == (
        date(2025, 4, 1),
        date(2026, 3, 31),
    )
    # January belongs to the financial year that began the April before.
    jan = period_in("this financial year", date(2027, 1, 15))
    assert jan is not None and jan.start == date(2026, 4, 1)
    q = period_in("leads this quarter", today)
    assert q is not None and (q.start, q.end) == (date(2026, 10, 1), today)
    lq = period_in("leads last quarter", today)
    assert lq is not None and (lq.start, lq.end) == (date(2026, 7, 1), date(2026, 9, 30))
    y = period_in("leads yesterday", today)
    assert y is not None and y.start == y.end == date(2026, 11, 29)
    lw = period_in("leads last week", today)  # 30 Nov 2026 is a Monday
    assert lw is not None and (lw.start, lw.end) == (date(2026, 11, 23), date(2026, 11, 29))
    for asked in (
        "sales from 1 Oct to 15 Nov",
        "between 01/10/2026 and 15/11/2026",
        "2026-10-01 to 2026-11-15",
        "Oct 1 to Nov 15",
    ):
        p = period_in(asked, today)
        assert p is not None and (p.kind, p.start, p.end) == (
            "custom",
            date(2026, 10, 1),
            date(2026, 11, 15),
        ), asked
    # The first named leads: "this month vs last month" is this month, compared with last.
    m = period_in("this month vs last month", today)
    assert m is not None and m.kind == "this_month"
    assert period_in("how are we doing", today) is None

    # The period before: the same days when this one is still running.
    b = before(period_in("this month", date(2026, 11, 20)), date(2026, 11, 20))  # type: ignore[arg-type]
    assert (b.start, b.end) == (date(2026, 10, 1), date(2026, 10, 20))
    b = before(last_fy, today)
    assert (b.start, b.end) == (date(2024, 4, 1), date(2025, 3, 31))
    b = before(period_in("1 Oct to 10 Oct", today), today)  # type: ignore[arg-type]
    assert (b.start, b.end) == (date(2026, 9, 21), date(2026, 9, 30))
    b = before(fy, today)
    assert (b.start, b.end) == (date(2025, 4, 1), date(2025, 11, 30))


def test_report_follow_ups_are_read_as_actions_on_the_last_report() -> None:
    from janus_api.core.reports import action_in
    from janus_api.crm.assistant import intent_of

    assert action_in("export this") == "csv"
    assert action_in("download it as csv") == "csv"
    assert action_in("as Excel please") == "excel"
    assert action_in("make a chart") == "chart"
    assert action_in("copy this table") == "copy"
    assert action_in("which deals are stuck?") is None
    for ask in ("export this", "make a chart", "as Excel", "copy this table"):
        assert intent_of(ask) is None, ask
    assert intent_of("make a chart of won deals by month") == "trend"
    assert intent_of("compare this month vs last month") == "numbers"


# ── The CRM chat ──
async def _ask(client: httpx.AsyncClient, who: H, question: str) -> dict[str, Any]:
    asked = await client.post(
        "/v1/crm/analytics/assistant", headers=who, json={"question": question}
    )
    assert asked.status_code == 200, asked.text
    return dict(asked.json())


async def _get(client: httpx.AsyncClient, who: H, path: str, **params: str) -> Any:
    got = await client.get(f"/v1/crm/analytics/{path}", headers=who, params=params)
    assert got.status_code == 200, got.text
    return got.json()


async def _lead(client: httpx.AsyncClient, who: H, name: str, phone: str, source: str) -> str:
    made = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": phone},
        json={"name": name, "phone": phone, "source": source},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _deal(client: httpx.AsyncClient, who: H, lead: str, amount: str, stage: str) -> int:
    made = await client.post(
        f"/v1/leads/{lead}/deal",
        headers=who,
        json={"name": "Order", "amount": amount, "stage": stage},
    )
    assert made.status_code == 200, made.text
    return int(made.json()["id"])


async def _sql(admin: AsyncEngine, sql: str, **params: Any) -> None:
    async with admin.begin() as db:
        await db.execute(text(sql), params)


async def _name(admin: AsyncEngine, email: str, name: str) -> int:
    async with admin.begin() as db:
        return int(
            await db.scalar(
                text("UPDATE users SET name = :n WHERE email = :e RETURNING id"),
                {"n": name, "e": email},
            )
        )


def _money(value: str | None) -> float:
    return float(value or 0)


async def _world(
    client: httpx.AsyncClient, mailbox: Mailbox, admin: AsyncEngine
) -> tuple[Any, H, H, int]:
    """An owner and two reps: Rahul won ₹50,000 this month and ₹30,000 last month; the owner has
    an open ₹20,000 proposal and lost a ₹15,000 deal on price; Priya has a website lead."""
    owner = await signup(client, mailbox)
    rahul = await accept_new(client, await invite(client, mailbox, owner, "rahul@example.com"))
    priya = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    rahul_id = await _name(admin, "rahul@example.com", "Rahul Verma")
    await _name(admin, "priya@example.com", "Priya Singh")

    kavya = await _lead(client, rahul, "Kavya Silks", "9811100001", "manual")
    await _deal(client, rahul, kavya, "50000", "won")
    older = await _lead(client, rahul, "Old Order Co", "9811100004", "referral")
    old_deal = await _deal(client, rahul, older, "30000", "won")
    menon = await _lead(client, owner.headers, "Menon Sarees", "9811100002", "manual")
    await _deal(client, owner.headers, menon, "20000", "proposal")
    lost_lead = await _lead(client, owner.headers, "Qureshi Rayon", "9811100005", "manual")
    lost = await _deal(client, owner.headers, lost_lead, "15000", "proposal")
    await _lead(client, priya, "Das Traders", "9811100003", "website")
    # Last month's win, and the lost deal. Noon on the 1st of last month (India time): inside
    # "the same days last month" whatever today's date is (on the 1st that is the 1st alone).
    await _sql(
        admin,
        f"UPDATE leads SET created_at = {LAST_MONTH} WHERE id = :l",
        l=int(older),
    )
    await _sql(
        admin,
        f"UPDATE deals SET won_at = {LAST_MONTH}, created_at = {LAST_MONTH} WHERE id = :d",
        d=old_deal,
    )
    await _sql(
        admin,
        "UPDATE deals SET stage = 'lost', lost_category = 'price', lost_at = now() WHERE id = :d",
        d=lost,
    )
    return owner, rahul, priya, rahul_id


def _rows(report: dict[str, Any], key: str) -> dict[str, dict[str, Any]]:
    return {str(r[key]): r for r in report["rows"]}


async def test_each_report_matches_sales_analytics_in_the_askers_scope(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rahul, priya, _ = await _world(client, mailbox, admin_engine)
    boss = owner.headers
    meta = await _get(client, boss, "meta")
    today = date.fromisoformat(meta["today"])
    last_end = today.replace(day=1) - timedelta(days=1)
    last_start = last_end.replace(day=1)

    # Pipeline by stage: the same as /pipeline.
    stages = (await _ask(client, boss, "pipeline by stage with values"))["report"]
    pipe = await _get(client, boss, "pipeline")
    assert stages["kind"] == "pipeline_by_stage" and stages["period"] is None
    assert [(r["stage"], r["deals"], r["value"]) for r in stages["rows"]] == [
        (s["label"], s["deals"], _money(s["value"])) for s in pipe["stages"]
    ]
    assert stages["totals"]["value"] == 20000 and stages["chart"]["type"] == "bar"
    assert [c["type"] for c in stages["columns"]] == ["text", "number", "money", "money"]

    # Sales by person this month: the same as /reps, and the period before is there.
    by_rep = (await _ask(client, boss, "sales report for this month by rep"))["report"]
    reps = {r["name"]: r for r in (await _get(client, boss, "reps"))["rows"]}
    rows = _rows(by_rep, "name")
    assert rows["Rahul Verma"]["won_value"] == _money(reps["Rahul Verma"]["wonValue"]) == 50000
    assert rows["Rahul Verma"]["won"] == reps["Rahul Verma"]["won"] == 1
    assert by_rep["period"]["start"] == today.replace(day=1).isoformat()
    before = {r["_key"]: r for r in by_rep["compare"]["rows"]}
    rahul_key = rows["Rahul Verma"]["_key"]
    assert before[rahul_key]["prev_won_value"] == 30000
    assert by_rep["compareOn"] is False
    # A rep: only their own row.
    own = (await _ask(client, rahul, "sales by rep this month"))["report"]
    assert [r["name"] for r in own["rows"]] == ["Rahul Verma"]
    assert own["note"].startswith("Only your own figures")

    # Sales by person last month: the same as /reps for those days.
    last = (await _ask(client, boss, "sales by rep last month"))["report"]
    reps_then = {
        r["name"]: r
        for r in (
            await _get(
                client, boss, "reps", **{"from": last_start.isoformat(), "to": last_end.isoformat()}
            )
        )["rows"]
    }
    assert (last["period"]["start"], last["period"]["end"]) == (
        last_start.isoformat(),
        last_end.isoformat(),
    )
    assert (
        _rows(last, "name")["Rahul Verma"]["won_value"]
        == _money(reps_then["Rahul Verma"]["wonValue"])
        == 30000
    )

    # Leads and conversion by source: the same as /sources.
    src = (await _ask(client, boss, "conversion rate by source"))["report"]
    sources = {s["label"]: s for s in await _get(client, boss, "sources")}
    assert src["kind"] == "conversion_by_source"
    for label, row in _rows(src, "source").items():
        assert (row["leads"], row["won"], row["conversion"]) == (
            sources[label]["leads"],
            sources[label]["won"],
            sources[label]["winPct"],
        ), label
    assert src["totals"]["leads"] == sum(s["leads"] for s in sources.values())
    leads_week = (await _ask(client, priya, "leads by source this week"))["report"]
    assert leads_week["totals"]["leads"] == 1  # Priya's own lead only

    # Top customers: by won value, a rep sees only their own.
    top = (await _ask(client, boss, "top 5 customers by revenue"))["report"]
    assert [(r["customer"], r["won_value"], r["deals"]) for r in top["rows"]] == [
        ("Kavya Silks", 50000, 1)
    ]
    assert top["rows"][0]["_href"].startswith("/customers/")
    assert (await _ask(client, priya, "top 5 customers by revenue")).get("report") is None

    # Won against target: the same as /summary and /target.
    made = await client.post(
        "/v1/targets",
        headers=boss,
        json={"period": today.strftime("%Y-%m"), "targetAmount": "100000", "ownerId": None},
    )
    assert made.status_code == 201, made.text
    tgt = (await _ask(client, boss, "how much have we won against target this month?"))["report"]
    summary = await _get(client, boss, "summary")
    target = await _get(client, boss, "target")
    rows = _rows(tgt, "_key")
    assert tgt["kind"] == "won_vs_target"
    assert rows["won"]["amount"] == _money(summary["current"]["wonValue"]) == 50000
    assert rows["won"]["count"] == summary["current"]["dealsWon"]
    assert rows["leads"]["count"] == summary["current"]["leadsIn"]
    assert rows["target"]["amount"] == _money(target["target"]) == 100000
    # Before the month's 7th day there is no pace to project, in the report as on /target.
    on_track = target["onTrack"]
    assert rows["on_track"]["amount"] == (_money(on_track) if on_track is not None else None)
    assert rows["open"]["amount"] == _money(summary["now"]["openValue"])

    # Losses by reason: the same as /losses.
    lost = (await _ask(client, boss, "why are we losing deals?"))["report"]
    losses = {x["label"]: x for x in await _get(client, boss, "losses")}
    assert [(r["reason"], r["deals"], r["value"]) for r in lost["rows"]] == [
        (label, x["deals"], _money(x["value"])) for label, x in losses.items()
    ]
    assert lost["chart"]["type"] == "pie"

    # Won value by month, this financial year: April to now, the total as /summary over the FY.
    fy_start = date(today.year if today.month >= 4 else today.year - 1, 4, 1)
    trend = (await _ask(client, boss, "won value by month this financial year"))["report"]
    assert (
        trend["period"]["start"] == fy_start.isoformat()
        and trend["period"]["end"] == today.isoformat()
    )
    months = (today.year - fy_start.year) * 12 + today.month - fy_start.month + 1
    assert len(trend["rows"]) == months
    fy_summary = await _get(
        client, boss, "summary", **{"from": fy_start.isoformat(), "to": today.isoformat()}
    )
    assert trend["totals"]["value"] == _money(fy_summary["current"]["wonValue"]) == 80000
    assert trend["chart"]["type"] == "line" or months <= 2

    # Follow-ups by person, today.
    per = await _ask(client, boss, "overdue follow-ups per rep")
    assert per["report"]["kind"] == "followups_by_person"


async def test_compare_export_history_and_the_models_report(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rahul, _priya, _ = await _world(client, mailbox, admin_engine)
    boss = owner.headers

    # Nothing to export yet: said plainly, no file.
    nothing = await _ask(client, boss, "export this")
    assert nothing["report"] is None and nothing["reportAction"] is None
    assert nothing["answer"].startswith("There is no report in this chat yet")

    # "Compare this month vs last month": the summary, with the period before turned on.
    cmp_ = await _ask(client, boss, "compare this month vs last month")
    report = cmp_["report"]
    assert cmp_["intent"] == "numbers" and report["compareOn"] is True
    before = {r["_key"]: r for r in report["compare"]["rows"]}
    assert before["won"]["prev_amount"] == 30000 and before["won"]["prev_count"] == 1
    assert "Against " in cmp_["answer"]

    # A report, then "export this as excel": the same report back, no model call needed.
    stages = await _ask(client, boss, "pipeline by stage")
    excel = await _ask(client, boss, "export this as excel")
    assert (
        excel["reportAction"] == "excel" and excel["report"]["title"] == stages["report"]["title"]
    )
    assert "CSV" in excel["answer"] and excel["intent"] == "report_action"
    chart = await _ask(client, boss, "make a chart")
    assert chart["reportAction"] == "chart" and chart["report"]["kind"] == "pipeline_by_stage"

    # The report is kept with the answer, so it redraws after a reload.
    kept = await client.get("/v1/ai/chats/crm-sales", headers=boss)
    assert kept.status_code == 200, kept.text
    turns = kept.json()
    by_q = {t["question"]: t for t in turns}
    assert by_q["pipeline by stage"]["meta"]["report"]["kind"] == "pipeline_by_stage"
    assert by_q["pipeline by stage"]["meta"]["report"]["rows"] == stages["report"]["rows"]
    # Another person's "export this" never sees the owner's report.
    other = await _ask(client, rahul, "export this")
    assert other["report"] is None

    # With the company's key: the model looks up figures by person; the report under its answer is
    # Janus's own, worked out again, and labelled as the model's pick.
    saved = await client.put(
        "/v1/ai/credentials/openai",
        headers=boss,
        json={"model": "gpt-4o-mini", "apiKey": "provider-key-1234"},
    )
    assert saved.status_code == 200, saved.text
    sent: list[dict[str, Any]] = []
    replies = [
        _tool_call("crm_figures", {"measure": "won", "group_by": "rep", "period": "last_month"}, 1),
        _said("Rahul won the most last month."),
    ]

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return replies.pop(0)

    provider_transport(monkeypatch, respond)
    ai = await _ask(client, boss, "which teammate did best last month?")
    assert ai["mode"] == "ai" and ai["answer"] == "Rahul won the most last month."
    assert ai["report"]["kind"] == "sales_by_rep" and ai["report"]["source"] == "ai"
    assert _rows(ai["report"], "name")["Rahul Verma"]["won_value"] == 30000
    # "Export this" after it: no model call.
    calls = len(sent)
    again = await _ask(client, boss, "download this as csv")
    assert len(sent) == calls and again["reportAction"] == "csv"
    assert again["report"]["kind"] == "sales_by_rep"


# ── The Business chat ──
async def _biz(client: httpx.AsyncClient, who: H, question: str, **extra: Any) -> dict[str, Any]:
    got = await client.post(
        "/v1/portfolio/intelligence/report", headers=who, json={"question": question, **extra}
    )
    assert got.status_code == 200, got.text
    return dict(got.json())


async def test_business_reports_match_the_portfolio_figures(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from janus_api.portfolio.periods import today_ist

    owner, rahul, _priya, _ = await _world(client, mailbox, admin_engine)
    boss = owner.headers
    today = today_ist()
    line = {"item": "Silk", "hsn": "1904", "qty": 1, "gst_rate": 0}
    for key, customer, rate in (
        ("i-1", "Kavya Silks", 150000_00),
        ("i-2", "Rao Textiles", 50000_00),
    ):
        made = await client.post(
            "/v1/finance/invoices",
            headers={**boss, "Idempotency-Key": key},
            json={
                "customer": customer,
                "invoice_date": today.isoformat(),
                "due_date": (today + timedelta(days=15)).isoformat(),
                "same_state": True,
                "lines": [{**line, "rate_paise": rate}],
            },
        )
        assert made.status_code == 201, made.text
        if key == "i-1":
            paid = await client.post(
                f"/v1/finance/invoices/{made.json()['id']}/payments",
                headers={**boss, "Idempotency-Key": "pay-1"},
                json={
                    "amount_paise": 40000_00,
                    "method": "UPI",
                    "reference": "UPI-1",
                    "paid_on": today.isoformat(),
                },
            )
            assert paid.status_code == 201, paid.text
    summary = await client.get("/v1/portfolio/summary", headers=boss)
    assert summary.status_code == 200, summary.text
    company = next(c for c in summary.json()["companies"] if c["current"])
    one = {"companyId": company["id"]}

    # Top customers by sales before GST: ranked, with each one's share; the total is the period's.
    top = await _biz(client, boss, "top 5 customers this month", **one)
    rows = top["report"]["rows"]
    assert [(r["customer"], r["sales"], r["share"]) for r in rows] == [
        ("Kavya Silks", 150000, 75.0),
        ("Rao Textiles", 50000, 25.0),
    ]
    assert top["report"]["totals"]["sales"] == float(company["period"]["current"]["invoiced"])
    assert top["text"].startswith(
        "Your top 2 customers this month, by sales before GST: Kavya Silks"
    )
    assert top["report"]["compare"]["rows"][0]["prev_sales"] == 0

    # Invoiced, collected and owed by month: this month's row is the period's, and owed today is
    # what customers owe now.
    money = await _biz(client, boss, "collected vs owed by month", **one)
    report = money["report"]
    assert report["kind"] == "collections_by_month" and len(report["rows"]) == 6
    now = report["rows"][-1]
    assert now["invoiced"] == float(company["period"]["current"]["invoiced"]) == 200000
    assert now["collected"] == float(company["period"]["current"]["collected"]) == 40000
    assert now["owed"] == float(company["money"]["receivable"]) == 160000
    assert report["chart"]["series"] == ["invoiced", "collected", "owed"]
    fy = await _biz(client, boss, "sales and collections by month this financial year", **one)
    assert (
        fy["report"]["period"]["start"]
        == date(today.year if today.month >= 4 else today.year - 1, 4, 1).isoformat()
    )

    # Sales by workspace: the workspaces add up to the company's won value.
    spaces = await _biz(client, boss, "sales by workspace this month", **one)
    assert spaces["report"]["kind"] == "sales_by_workspace"
    won = sum(r["won_value"] or 0 for r in spaces["report"]["rows"])
    assert won == float(company["period"]["current"]["wonValue"]) == 50000

    # The CRM's reports, company-wide: the same as Sales Analytics for the owner.
    stages = await _biz(client, boss, "pipeline by stage", **one)
    pipe = await _get(client, boss, "pipeline")
    assert [r["value"] for r in stages["report"]["rows"]] == [
        _money(s["value"]) for s in pipe["stages"]
    ]

    # Not a report: nothing, and Janus rules answer on the page as before.
    assert await _biz(client, boss, "how much profit did we make?", **one) == {
        "text": None,
        "report": None,
    }
    # Someone without the Portfolio gets nothing at all.
    denied = await client.post(
        "/v1/portfolio/intelligence/report", headers=rahul, json={"question": "top 5 customers"}
    )
    assert denied.status_code == 403

    # A model's answer carries the same report, and is given its rows to quote.
    saved = await client.put(
        f"/v1/portfolio/companies/{company['id']}/ai/openai",
        headers=boss,
        json={"model": "gpt-4o-mini", "apiKey": "sk-test-key-1234"},
    )
    assert saved.status_code == 200, saved.text
    sent: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return _said("Kavya Silks is the biggest customer.")

    provider_transport(monkeypatch, respond)
    asked = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=boss,
        json={"question": "top 5 customers this month", "model": f"{company['id']}:openai", **one},
    )
    assert asked.status_code == 200, asked.text
    assert asked.json()["report"]["rows"] == rows and asked.json()["report"]["source"] == "ai"
    assert "Report “Top 2 customers by sales, this month”" in sent[0]["messages"][0]["content"]
