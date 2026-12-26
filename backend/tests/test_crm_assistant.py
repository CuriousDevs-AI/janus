"""Janus Intelligence in CRM & Sales answers what was asked, from the asker's own scope: intents are
scored, never the first common word ("today", "sales"); reports by stage, person, source and
customer; another rep's figures are refused plainly; and what it cannot do it says (Intelligence
QA, 30 Nov 2026)."""

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

IST = ZoneInfo("Asia/Kolkata")
H = dict[str, str]


def test_questions_go_to_the_intent_that_fits_them() -> None:
    from janus_api.crm import action_rules, assistant

    asks = {
        # A bare "today" or "sales" no longer decides.
        "what's the weather today": None,
        "compare this month vs last month": "numbers",
        "make a chart of won deals by month": "trend",
        "how many leads did I get today": "leads_in",
        "leads I got today": "leads_in",
        "show me my cold leads": "cold_leads",
        "which deals have gone cold? any cold deals": "stuck",
        "sales report for this month by rep": "reps",
        "top 5 customers by revenue": "top_customers",
        "pipeline by stage with values": "stages",
        "which stage has the most money": "stages",
        "kis stage mein kitne deals hain": "stages",
        "When was the lead Meena Rao created and what stage is it in?": None,
        "What stage is the Kavya Silks deal at?": None,
        "which leads came from IndiaMART this week": "leads_in",
        "conversion rate by source": "sources",
        "overdue follow-ups per rep": "followups",
        "What follow-ups are due today?": "followups",
        "aaj kis ko call karna hai?": "followups",
        "is mahine ki sales kitni hui?": "numbers",
        "kitne deals haar gaye is mahine": "losses",
        "Which new leads have nobody contacted?": "not_contacted",
    }
    for question, intent in asks.items():
        assert assistant.intent_of(question) == intent, (question, assistant.scores(question))
    # Questions stay questions, even without "?" and with "won" or "haar" in them.
    for question in [
        *asks,
        "show Arjun Mehta's deals and how much he won",
        "Won value by salesperson this month",
        "lost deals this quarter",
        "make a chart of won deals by month",
        *assistant.CAN_ANSWER,
    ]:
        assert action_rules.kind_of(question) is None, question
    # Requests for work still are (commit 995d76e).
    assert action_rules.kind_of("add a follow-up task tomorrow 11am") == "create_task"
    assert action_rules.kind_of("assign unassigned leads round-robin") == "assign_lead"
    assert action_rules.kind_of("Gupta deal won") == "move_stage"
    assert action_rules.kind_of("move the won deals to lost") == "move_stage"
    assert action_rules.BULK.search("assign unassigned leads round-robin")
    assert not action_rules.BULK.search("give lead #12 to priya")


def test_the_period_is_read_from_the_question() -> None:
    from datetime import date

    from janus_api.crm.assistant import period_of

    today = date(2026, 11, 30)  # a Monday
    day = period_of("leads aaj", today)
    assert day is not None and (day.label, day.start, day.end) == ("today", today, today)
    week = period_of("leads this week", today)
    assert week is not None and (week.start, week.end) == (date(2026, 11, 30), today)
    last = period_of("won last month", today)
    assert last is not None and (last.start, last.end) == (date(2026, 10, 1), date(2026, 10, 31))
    assert period_of("how are we doing", today) is None


async def _ask(client: httpx.AsyncClient, who: H, question: str) -> dict[str, Any]:
    asked = await client.post(
        "/v1/crm/analytics/assistant", headers=who, json={"question": question}
    )
    assert asked.status_code == 200, asked.text
    return dict(asked.json())


async def _lead(client: httpx.AsyncClient, who: H, name: str, phone: str) -> dict[str, Any]:
    made = await client.post(
        "/v1/leads",
        headers={**who, "Idempotency-Key": phone},
        json={"name": name, "phone": phone, "source": "manual"},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def _deal(client: httpx.AsyncClient, who: H, lead: str, amount: str, stage: str) -> None:
    made = await client.post(
        f"/v1/leads/{lead}/deal",
        headers=who,
        json={"name": "Order", "amount": amount, "stage": stage},
    )
    assert made.status_code == 200, made.text


async def _name(admin: AsyncEngine, email: str, name: str) -> int:
    async with admin.begin() as db:
        return int(
            await db.scalar(
                text("UPDATE users SET name = :n WHERE email = :e RETURNING id"),
                {"n": name, "e": email},
            )
        )


async def test_reports_refusals_and_honest_answers_in_the_askers_scope(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    from janus_api.crm import action_rules, assistant

    owner = await signup(client, mailbox)
    rahul = await accept_new(client, await invite(client, mailbox, owner, "rahul@example.com"))
    priya = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    rahul_id = await _name(admin_engine, "rahul@example.com", "Rahul Verma")
    await _name(admin_engine, "priya@example.com", "Priya Singh")

    kavya = await _lead(client, rahul, "Kavya Silks", "9811100001")
    await _deal(client, rahul, kavya["id"], "50000", "won")
    menon = await _lead(client, owner.headers, "Menon Sarees", "9811100002")
    await _deal(client, owner.headers, menon["id"], "20000", "proposal")
    await _lead(client, priya, "Das Traders", "9811100003")
    now = datetime.now(IST)
    due = min(now + timedelta(minutes=5), now.replace(hour=23, minute=59, second=0))
    task = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "call",
            "subject": "Call Kavya about the sample",
            "contactId": kavya["customerId"],
            "dueAt": due.isoformat(),
            "assignedTo": str(rahul_id),
        },
    )
    assert task.status_code in (200, 201), task.text

    # Nothing fits: said plainly, with what it can answer.
    weather = await _ask(client, rahul, "what's the weather today")
    assert weather["intent"] is None and weather["answer"].startswith(assistant.CANT_ANSWER)
    chart = await _ask(client, owner.headers, "make a chart of won deals by month")
    assert chart["intent"] == "trend" and chart["proposals"] == []
    assert chart["report"]["chart"] and chart["reportAction"] == "chart"

    today = await _ask(client, rahul, "how many leads did I get today")
    assert today["intent"] == "leads_in"
    assert today["answer"].startswith("1 lead came in today"), today
    india = await _ask(client, owner.headers, "which leads came from IndiaMART this week")
    assert india["answer"].startswith("No lead came from IndiaMart this week."), india
    assert [i["label"] for i in india["items"]] == ["Manual"]
    assert india["items"][0]["detail"].startswith("3 leads · 1 won")

    stages = await _ask(client, owner.headers, "pipeline by stage with values")
    assert stages["intent"] == "stages"
    assert stages["answer"].startswith("You have ₹20,000 open in 1 deal, by stage")
    assert len(stages["items"]) == 1 and stages["items"][0]["detail"].startswith("1 deal · ₹20,000")

    # One lead's stage is not a question about the pipeline: no table of it, nor its figures.
    one = await _ask(client, owner.headers, "What stage is the lead Menon Sarees in?")
    assert one["report"] is None and "by stage (" not in one["answer"], one
    assert one["intent"] is None and one["items"] == []

    by_rep = await _ask(client, owner.headers, "sales report for this month by rep")
    assert by_rep["intent"] == "reps"
    lines = {i["label"]: i["detail"] for i in by_rep["items"]}
    assert lines["Rahul Verma"].startswith("1 new lead · won 1 (₹50,000)"), lines
    assert lines["Priya Singh"].startswith("1 new lead · won 0"), lines
    won = await _ask(client, owner.headers, "Won value by salesperson this month")
    assert won["report"]["kind"] == by_rep["report"]["kind"] and won["proposals"] == [], won
    own = await _ask(client, rahul, "sales report for this month by rep")
    assert own["answer"].startswith("I can only show your own figures.")
    assert [i["label"] for i in own["items"]] == ["Rahul Verma"]

    top = await _ask(client, owner.headers, "top 5 customers by revenue")
    assert top["intent"] == "top_customers"
    assert [(i["label"], i["detail"]) for i in top["items"]] == [
        ("Kavya Silks", "₹50,000 won · 1 deal")
    ]
    assert top["items"][0]["href"] == f"/customers/{kavya['customerId']}"
    # A rep sees only their own customers.
    assert (await _ask(client, priya, "top 5 customers by revenue"))["items"] == []

    # Another rep's figures: refused plainly, never the asker's own in their place.
    other = await _ask(client, priya, "show Rahul Verma's deals and how much he won")
    assert other["answer"] == "I can only show your own figures, not Rahul Verma's."
    named = await _ask(client, owner.headers, "how much has Rahul won this month")
    assert named["answer"].startswith("This month Rahul Verma has won ₹50,000 from 1 deal")

    due_now = await _ask(client, owner.headers, "What follow-ups are due today?")
    assert due_now["answer"] == "You have 1 due today.", due_now
    per_rep = await _ask(client, owner.headers, "overdue follow-ups per rep")
    assert {i["label"]: i["detail"] for i in per_rep["items"]} == {
        "Rahul Verma": "0 overdue · 1 due today"
    }
    cold = await _ask(client, rahul, "show me my cold leads")
    assert cold["intent"] == "cold_leads" and "No open lead" in cold["answer"]

    # Bulk assignment is not something it does: said so, and nothing is proposed.
    bulk = await _ask(client, owner.headers, "assign unassigned leads round-robin")
    assert bulk["answer"] == action_rules.BULK_CANT and bulk["proposals"] == []

    # The Business summary counts the same follow-ups as CRM (one definition).
    summary = await client.get("/v1/portfolio/summary", headers=owner.headers)
    assert summary.status_code == 200, summary.text
    crm = next(c for c in summary.json()["companies"] if c["current"])["crm"]
    assert (crm["followUpsToday"], crm["followUpsOverdue"]) == (1, 0)
    assert [f["name"] for f in crm["followUpList"]] == ["Call Kavya about the sample"]


def test_hinglish_won_questions_read_as_numbers() -> None:
    from janus_api.crm import assistant

    for ask in ("is mahine kitne deals jeete", "kitna bika is mahine", "is month kitne deal jite"):
        assert assistant.intent_of(ask) == "numbers", ask


def test_a_report_table_in_the_model_text_is_dropped() -> None:
    from janus_api.crm import assistant

    text = (
        "Here is your pipeline.\n\n| Stage | Deals |\n|---|---|\n| New | 6 |"
        "\n\nMost value sits in New."
    )
    assert assistant.without_table(text) == "Here is your pipeline.\n\nMost value sits in New."
    assert assistant.without_table("| a | b |") == "| a | b |"


async def test_invoice_questions_get_finance_figures_or_where_to_look_never_none(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    from janus_api.crm import assistant

    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    raised = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, "Idempotency-Key": "ask-inv-1"},
        json={
            "customer": "Kavya Rao",
            "customer_company": "",
            "invoice_date": "2026-10-01",
            "due_date": "2026-10-31",
            "same_state": True,
            "lines": [
                {"item": "Sarees", "hsn": "5007", "qty": 2, "rate_paise": 500000, "gst_rate": 0}
            ],
        },
    )
    assert raised.status_code == 201, raised.text
    number = raised.json()["number"]

    # A role with money: the invoice, what is owed and since when, from Finance.
    asked = await _ask(
        client, owner.headers, "Which customers have unpaid invoices and how much do they owe?"
    )
    assert asked["mode"] == "rules" and asked["intent"] == "invoices"
    assert asked["answer"] == (
        "All customers: 1 invoice unpaid, ₹10,000 in all; 1 is past due, ₹10,000."
    ), asked
    assert [(i["label"], i["detail"]) for i in asked["items"]] == [
        (f"{number} · Kavya Rao", "₹10,000 due since 31 Oct 2026")
    ]
    # A role without it: where to look, never "no overdue invoices".
    told = await _ask(client, rep, "Which of my customers have overdue invoices?")
    assert told["answer"] == assistant.NO_INVOICES_FOR_ROLE and told["items"] == []
    # Overdue follow-ups are still the CRM's own question.
    assert assistant.intent_of("overdue follow-ups per rep") == "followups"
    assert not assistant.INVOICE_WORDS.search("what follow-ups are overdue today")
    # Deal terms are the CRM's: "payment terms" is not a question about invoices.
    assert not assistant.INVOICE_WORDS.search("which deals have payment terms pending")


async def test_a_question_naming_a_customer_gets_that_customers_dues(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    from janus_api.crm import assistant

    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    rep_id = (await client.get("/v1/me", headers=rep)).json()["user"]["id"]
    leads = {}
    for name, company in [("Meera Shah", "Shah Fabrics"), ("Mrs Meera Shah Iyer", "")]:
        made = await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": f"lead-{name}"},
            json={"name": name, "phone": f"98765{len(leads):05d}", "company": company},
        )
        assert made.status_code == 201, made.text
        leads[name] = made.json()
    for key, (customer, company, rupees) in enumerate(
        [("Meera Shah", "Shah Fabrics", 4000), ("Mrs Meera Shah Iyer", "", 9000)]
    ):
        raised = await client.post(
            "/v1/finance/invoices",
            headers={**owner.headers, "Idempotency-Key": f"ask-dues-{key}"},
            json={
                "customer": customer,
                "customer_company": company,
                "invoice_date": "2026-10-01",
                "due_date": "2026-10-31",
                "same_state": True,
                "lines": [
                    {
                        "item": "Cloth",
                        "hsn": "5007",
                        "qty": 1,
                        "rate_paise": rupees * 100,
                        "gst_rate": 0,
                    }
                ],
            },
        )
        assert raised.status_code == 201, raised.text
    meera = leads["Meera Shah"]["customerId"]
    account = (await client.get(f"/v1/contacts/{meera}/account", headers=owner.headers)).json()
    assert account["due"] == "4000.00"

    # The named customer's own dues, as their Account tab has them, not the company's total.
    asked = await _ask(client, owner.headers, "How much does Meera Shah owe us?")
    assert asked["intent"] == "invoices"
    assert asked["answer"] == "Meera Shah owes ₹4,000; 1 is past due, ₹4,000.", asked
    assert [i["detail"] for i in asked["items"]] == ["₹4,000 due since 31 Oct 2026"]
    # The longer name held in the question is the customer meant.
    longer = await _ask(client, owner.headers, "Kya Mrs Meera Shah Iyer ka payment baaki hai?")
    assert longer["answer"].startswith("Mrs Meera Shah Iyer owes ₹9,000;"), longer
    # Nobody named: every customer, and the answer says so.
    every = await _ask(client, owner.headers, "Which customers have unpaid invoices?")
    assert every["answer"].startswith("All customers: 2 invoices unpaid, ₹13,000 in all"), every

    # Her salesperson learns what her Account tab tells them: past due, no amounts.
    assigned = await client.post(
        "/v1/leads/assign",
        headers=owner.headers,
        json={"leadIds": [leads["Meera Shah"]["id"]], "ownerId": rep_id},
    )
    assert assigned.status_code == 200, assigned.text
    told = await _ask(client, rep, "How much does Meera Shah owe us?")
    assert told["answer"].startswith("Meera Shah has 1 invoice past due, the oldest by"), told
    assert "₹" not in told["answer"] and told["items"] == []
    # A customer out of the rep's reach is not named to them: the general answer, no figures.
    hidden = await _ask(client, rep, "How much does Mrs Meera Shah Iyer owe us?")
    assert hidden["answer"] == assistant.NO_INVOICES_FOR_ROLE, hidden
