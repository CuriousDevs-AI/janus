import json
import re
from typing import Any

import httpx
import pytest
from pydantic import HttpUrl
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.core.config import get_settings
from janus_api.crm.field_security import ASK_AGAIN
from janus_api.portfolio import schemas
from janus_api.portfolio.intelligence import SYSTEM, facts_for
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, login, signup
from tests.test_ai import provider_transport
from tests.test_ip_allowlist import at


def _chat(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "call-1",
            "model": "gpt-4o-mini",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 900, "completion_tokens": 40, "total_tokens": 940},
        },
    )


async def test_a_plan_step_is_kept_under_its_title_and_can_be_dropped(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    company = str(owner.tenant_id)
    title = "Plan · won-not-invoiced · 2027-01-07"
    body = "Plan to 7 Jan 2027: Invoice every won deal within a day of winning it."
    added = await client.post(
        "/v1/portfolio/knowledge",
        headers=owner.headers,
        json={"companyId": company, "kind": "fact", "title": title, "body": body},
    )
    assert added.status_code == 201, added.text
    # The Advisor finds its plan steps by their title, after a reload too.
    listed = (await client.get("/v1/portfolio/knowledge", headers=owner.headers)).json()
    [step] = [item for item in listed if item["kind"] == "fact"]
    assert (step["title"], step["body"], step["status"]) == (title, body, "approved")
    dropped = await client.delete(
        f"/v1/portfolio/companies/{company}/knowledge/{step['id']}", headers=owner.headers
    )
    assert dropped.status_code == 204, dropped.text
    assert (await client.get("/v1/portfolio/knowledge", headers=owner.headers)).json() == []


async def test_a_model_answers_only_from_the_portfolio_and_cites_it(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    models = await client.get("/v1/portfolio/intelligence/models", headers=owner.headers)
    assert models.status_code == 200, models.text
    assert [option["id"] for option in models.json()["options"]] == ["rules"]
    company = models.json()["companies"][0]
    assert company["keys"] == [] and company["capUsd"] == "5"

    saved = await client.put(
        f"/v1/portfolio/companies/{company['id']}/ai/openai",
        headers=owner.headers,
        json={"model": "gpt-4o-mini", "apiKey": "sk-test-key-1234"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["keyLastFour"] == "1234" and "apiKey" not in saved.json()
    options = (await client.get("/v1/portfolio/intelligence/models", headers=owner.headers)).json()
    model = f"{company['id']}:openai"
    assert [option["id"] for option in options["options"]] == ["rules", model]

    fact = await client.post(
        "/v1/portfolio/knowledge",
        headers=owner.headers,
        json={
            "companyId": company["id"],
            "kind": "fact",
            "title": "Payments",
            "body": "GST is filed by our CA, Mehta and Co.",
        },
    )
    assert fact.status_code == 201, fact.text
    document = await client.post(
        "/v1/portfolio/knowledge",
        headers=owner.headers,
        json={
            "companyId": company["id"],
            "kind": "document",
            "title": "Refund policy",
            "body": "Refunds are given within 14 days of delivery. " * 40
            + "\n\nWarranty covers motors for two years.",
        },
    )
    assert document.status_code == 201, document.text
    assert len(document.json()) == 2  # kept in passages

    sent: list[dict[str, Any]] = []
    replies = iter(
        [
            "Refunds are given within 14 days [D1]. Sales this period are {sales} [{sales_id}].\n"
            "REMEMBER Mumbai Traders: Pays suppliers on the 20th.",
            "Same as before [{sales_id}].",
        ]
    )

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        system = body["messages"][0]["content"]
        sales_id = re.search(r"\[(F\d+)\] Mumbai Traders sales this period", system)
        assert sales_id, system
        return _chat(next(replies).format(sales="₹0", sales_id=sales_id.group(1)))

    provider_transport(monkeypatch, respond)
    asked = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "What is our refund policy, and how are sales?", "model": model},
    )
    assert asked.status_code == 200, asked.text
    answer = asked.json()
    system = sent[0]["messages"][0]["content"]
    assert "Use ONLY the numbered facts" in system
    assert "[K1] Mumbai Traders: GST is filed by our CA" in system
    assert '[D1] Mumbai Traders, from "Refund policy"' in system
    assert "REMEMBER" not in answer["answer"]
    assert answer["grounded"] is True
    assert [source["id"][0] for source in answer["sources"]] == ["D", "F"]
    assert answer["suggested"] == ["Mumbai Traders: Pays suppliers on the 20th."]
    assert answer["model"] == "gpt-4o-mini (openai)"

    knowledge = (await client.get("/v1/portfolio/knowledge", headers=owner.headers)).json()
    suggested = [item for item in knowledge if item["status"] == "suggested"]
    assert [item["body"] for item in suggested] == ["Pays suppliers on the 20th."]

    # A follow-up carries the earlier question and answer.
    again = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "And now?", "model": model},
    )
    assert again.status_code == 200, again.text
    roles = [message["role"] for message in sent[1]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert "[K" in sent[1]["messages"][0]["content"]
    # The suggested fact is not used until the owner approves it.
    assert "Pays suppliers on the 20th" not in sent[1]["messages"][0]["content"]
    approved = await client.put(
        f"/v1/portfolio/companies/{company['id']}/knowledge/{suggested[0]['id']}/approve",
        headers=owner.headers,
    )
    assert approved.status_code == 204, approved.text

    history = (await client.get("/v1/portfolio/intelligence/history", headers=owner.headers)).json()
    assert [item["question"] for item in history] == [
        "What is our refund policy, and how are sales?",
        "And now?",
    ]
    cleared = await client.delete("/v1/portfolio/intelligence/history", headers=owner.headers)
    assert cleared.status_code == 204
    assert (
        await client.get("/v1/portfolio/intelligence/history", headers=owner.headers)
    ).json() == []

    # Asked from Business Management: only that company's records, and only a company of theirs.
    provider_transport(monkeypatch, lambda request: _chat("Sales are steady."))
    scoped = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "Sales?", "model": model, "companyId": company["id"]},
    )
    assert scoped.status_code == 200, scoped.text
    elsewhere = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "Sales?", "model": model, "companyId": "999999"},
    )
    assert elsewhere.status_code == 404, elsewhere.text
    # From a department's chat, the model is told which figures to lead with.
    prompts: list[str] = []

    def department(request: httpx.Request) -> httpx.Response:
        prompts.append(json.loads(request.content)["messages"][0]["content"])
        return _chat("Nobody is on leave today.")

    provider_transport(monkeypatch, department)
    hr = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "Leave?", "model": model, "companyId": company["id"], "topic": "people"},
    )
    assert hr.status_code == 200, hr.text
    assert "Asked from the HR & People" in prompts[0]

    # Janus rules answer on the page, not here; a spent budget stops the model.
    rules = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "Sales?", "model": "rules"},
    )
    assert rules.status_code == 422
    monkeypatch.setattr(get_settings(), "portfolio_ai_monthly_usd", 0)
    capped = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "Sales?", "model": model},
    )
    assert capped.status_code == 429 and capped.json()["error"]["code"] == "ai_budget_reached"
    monkeypatch.setattr(get_settings(), "portfolio_ai_monthly_usd", 5)
    # Two questions were asked today; clearing the history does not reset the count.
    monkeypatch.setattr(get_settings(), "portfolio_ai_daily_questions", 2)
    limited = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "Sales?", "model": model},
    )
    assert limited.status_code == 429 and limited.json()["error"]["code"] == "question_limit"


async def test_a_local_model_server_needs_the_operator_to_allow_it(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    company = (await client.get("/v1/portfolio/intelligence/models", headers=owner.headers)).json()[
        "companies"
    ][0]
    url = f"/v1/portfolio/companies/{company['id']}/ai/openai_compatible"
    ollama = {"model": "llama3.1", "apiKey": "ollama-local", "baseUrl": "http://localhost:11434/v1"}
    refused = await client.put(url, headers=owner.headers, json=ollama)
    assert refused.status_code == 422, refused.text
    monkeypatch.setattr(
        get_settings(),
        "ai_allowed_base_urls",
        [HttpUrl(ollama["baseUrl"]), HttpUrl("http://models.example/v1")],
    )
    plain = await client.put(
        url, headers=owner.headers, json={**ollama, "baseUrl": "http://models.example/v1"}
    )
    assert plain.status_code == 422, plain.text  # plain HTTP only on this machine
    allowed = await client.put(url, headers=owner.headers, json=ollama)
    assert allowed.status_code == 200, allowed.text
    options = (await client.get("/v1/portfolio/intelligence/models", headers=owner.headers)).json()
    local = options["options"][1]
    assert local["free"] is True and local["label"] == "llama3.1"


async def test_free_providers_each_keep_their_own_key_and_fixed_address(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    listed = (await client.get("/v1/portfolio/intelligence/models", headers=owner.headers)).json()
    free = {item["id"]: item for item in listed["free"]}
    assert {"openrouter", "gemini", "groq", "cerebras", "mistral", "huggingface"} <= set(free)
    assert free["openrouter"]["baseUrl"] == "https://openrouter.ai/api/v1"
    assert all(model.endswith(":free") for model in free["openrouter"]["models"])
    company = listed["companies"][0]["id"]
    for provider, model in (
        ("openrouter", "meta-llama/llama-3.3-70b-instruct:free"),
        ("groq", "openai/gpt-oss-120b"),
    ):
        saved = await client.put(
            f"/v1/portfolio/companies/{company}/ai/{provider}",
            headers=owner.headers,
            json={"model": model, "apiKey": f"{provider}-key-1234"},
        )
        assert saved.status_code == 200, saved.text
    # No address is accepted for a built-in provider: it always uses the official one.
    moved = await client.put(
        f"/v1/portfolio/companies/{company}/ai/groq",
        headers=owner.headers,
        json={"model": "x", "baseUrl": "https://evil.example/v1"},
    )
    assert moved.status_code == 422
    options = (await client.get("/v1/portfolio/intelligence/models", headers=owner.headers)).json()
    shown = {option["id"]: option for option in options["options"]}
    assert shown[f"{company}:openrouter"]["free"] is True
    assert shown[f"{company}:groq"]["free"] is True

    hosts: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        hosts.append(f"{request.url.host}{request.url.path}")
        return _chat("Nothing on record answers that.")

    provider_transport(monkeypatch, respond)
    for provider in ("openrouter", "groq"):
        asked = await client.post(
            "/v1/portfolio/intelligence/ask",
            headers=owner.headers,
            json={"question": "How are sales?", "model": f"{company}:{provider}"},
        )
        assert asked.status_code == 200, asked.text
    assert hosts == [
        "openrouter.ai/api/v1/chat/completions",
        "api.groq.com/openai/v1/chat/completions",
    ]


async def test_quiet_leads_are_open_leads_nobody_has_touched_for_three_days(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    for key, name in (("quiet-1", "Meera Traders"), ("fresh-1", "Ravi Textiles")):
        made = await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": key},
            json={"name": name, "phone": "98765432" + ("10" if key == "quiet-1" else "11")},
        )
        assert made.status_code == 201, made.text
    async with admin_engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE leads SET last_activity_at = now() - interval '5 days' WHERE contact_id ="
                " (SELECT id FROM contacts WHERE name = 'Meera Traders')"
            )
        )
    crm = (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()["companies"][0][
        "crm"
    ]
    assert crm["quietLeads"] == 1
    [quiet] = crm["quietList"]
    # Counted in whole days in India, so five days ago is 5 or, near midnight, 6.
    assert quiet["name"] == "Meera Traders" and quiet["days"] in (5, 6)
    # The Leads list those lines open holds the same leads.
    from janus_api.crm.overview import QUIET_LEADS

    assert QUIET_LEADS == "/leads?workspace=crm-sales&quiet=1"
    listed = await client.get("/v1/leads?quiet=true", headers=owner.headers)
    assert listed.headers["X-Total-Count"] == "1"
    assert [lead["contactName"] for lead in listed.json()] == ["Meera Traders"]


async def test_the_advisor_opens_the_won_deals_not_invoiced_and_the_top_customer(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    from tests.test_crm_deals_quotes import _deal
    from tests.test_finance_records import INVOICE

    owner = await signup(client, mailbox)
    ids = []
    for key in ("unbilled-1", "billed-1"):
        deal_id = await _deal(client, owner, key)
        deal = (await client.get(f"/v1/deals/{deal_id}", headers=owner.headers)).json()
        won = await client.put(
            f"/v1/deals/{deal_id}",
            headers=owner.headers,
            json={
                "name": deal["name"],
                "amount": "5000",
                "stage": "won",
                "version": deal["version"],
            },
        )
        assert won.status_code == 200, won.text
        ids.append(deal_id)
    billed = await client.post(
        "/v1/finance/invoices",
        headers={**owner.headers, "Idempotency-Key": "bill-won"},
        json={**INVOICE, "deal_ref": ids[1]},
    )
    assert billed.status_code == 201, billed.text

    advice = await client.get("/v1/business/advisor", headers=owner.headers)
    assert advice.status_code == 200, advice.text
    [unbilled] = [f for f in advice.json()["findings"] if f["id"] == "won-not-invoiced"]
    assert unbilled["sees"].startswith("1 deal won this period")
    path, query = unbilled["href"].split("?")
    params = dict(part.split("=") for part in query.split("&"))
    assert path == "/deals" and params["status"] == "won" and params["uninvoiced"] == "1"
    # The list it opens, read as the Deals page asks for it, holds that one deal.
    listed = await client.get(
        f"/v1/deals?status=won&uninvoiced=true&won_from={params['wonFrom']}"
        f"&won_to={params['wonTo']}",
        headers=owner.headers,
    )
    assert listed.status_code == 200, listed.text
    assert [deal["id"] for deal in listed.json()] == [ids[0]]
    assert listed.headers["X-Total-Count"] == "1"
    later = await client.get("/v1/deals?status=won&won_from=2999-01-01", headers=owner.headers)
    assert later.json() == []

    # One customer with 40% or more of sales opens that customer, not every lead.
    from janus_api.business.advisor import findings

    summary = schemas.PortfolioSummary.model_validate(
        (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()
    )
    heavy = summary.companies[0].model_copy(
        update={
            "customers": [
                schemas.CustomerMove(name="Kavya Silks & Co", current="900.00", previous="0"),
                schemas.CustomerMove(name="Ravi Textiles", current="100.00", previous="0"),
            ]
        }
    )
    [top] = [f for f in findings(heavy) if f.id == "customer-concentration"]
    assert top.href == "/customers?workspace=crm-sales&q=Kavya+Silks+%26+Co"


async def test_the_model_is_told_follow_ups_due_and_won_deals_not_invoiced(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    summary = await client.get("/v1/portfolio/summary", headers=owner.headers)
    assert summary.status_code == 200, summary.text
    view = schemas.PortfolioSummary.model_validate(summary.json())
    [company] = view.companies
    name = company.name
    lines = [source.text for source in facts_for(view)]
    assert (
        f"{name} follow-ups (calls, meetings and tasks) due today: 0; overdue (day passed, with"
        " leads past their follow-up date and no task): 0." in lines
    )
    assert f"{name} deals won this period with no invoice raised yet: 0, worth ₹0." in lines

    busy = company.model_copy(
        update={
            "crm": company.crm.model_copy(
                update={
                    "followUpsToday": 8,
                    "followUpsOverdue": 1,
                    "followUpList": [
                        schemas.DueFollowUp(id="46", name="Overflow Lead", on="2026-11-30")
                    ],
                }
            ),
            "wonNotInvoiced": 3,
            "wonNotInvoicedValue": "1170000.00",
        }
    )
    texts = {
        source.text: source.id
        for source in facts_for(view.model_copy(update={"companies": [busy]}))
    }
    assert (
        f"{name} follow-ups (calls, meetings and tasks) due today: 8; overdue (day passed, with"
        " leads past their follow-up date and no task): 1."
        " Earliest due: Overflow Lead (2026-11-30)." in texts
    )
    # The Advisor says the same count with the same noun, and opens CRM's overdue list.
    from janus_api.business.advisor import findings
    from janus_api.crm.overview import OVERDUE_FOLLOW_UPS

    [late] = [f for f in findings(busy) if f.id == "follow-ups-overdue"]
    assert late.sees.startswith("1 follow-up is past the day promised")
    assert late.href == OVERDUE_FOLLOW_UPS and late.measure.now == 1
    won = f"{name} deals won this period with no invoice raised yet: 3, worth ₹11.7L."
    # Numbered like every other fact, so the model can cite it.
    assert re.fullmatch(r"F\d+", texts[won])

    # Without money, the won-not-invoiced line is left out rather than shown as 0.
    hidden = view.model_copy(update={"companies": [busy.model_copy(update={"money": None})]})
    assert not any("no invoice raised" in source.text for source in facts_for(hidden))

    # Hinglish typed in Roman letters is answered in Roman letters.
    assert "Roman-letter Hinglish answer, never Devanagari" in SYSTEM


async def test_history_and_memory_leave_out_a_company_the_session_cannot_reach(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A question that drew on a company is not shown, nor sent to a model as memory, while the
    session does not meet that company's sign-in rules (auth/reach.py); it is back once it does."""
    secret = "Acme Foods overdraft limit is 40 lakh with Canara"
    sent: list[list[dict[str, str]]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        sent.append(messages)
        lines = [line for line in messages[0]["content"].splitlines() if "Acme Foods" in line]
        return _chat(" ".join(lines) or "Nothing about Acme Foods.")

    provider_transport(monkeypatch, respond)
    owner = await signup(client, mailbox, "owner@acme-test.in")
    a = owner.tenant_id
    created = await client.post(
        "/v1/portfolio/companies", headers=owner.headers, json={"name": "Acme Foods"}
    )
    assert created.status_code == 201, created.text
    b = int(created.json()["id"])
    key = await client.put(
        f"/v1/portfolio/companies/{a}/ai/openai",
        headers=owner.headers,
        json={"model": "gpt-4o-mini", "apiKey": "sk-test-key-1234"},
    )
    assert key.status_code == 200, key.text
    fact = await client.post(
        "/v1/portfolio/knowledge",
        headers=owner.headers,
        json={"companyId": str(b), "kind": "fact", "title": "Overdraft", "body": secret},
    )
    assert fact.status_code == 201, fact.text
    model = f"{a}:openai"
    first = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=owner.headers,
        json={"question": "What is the Acme Foods overdraft?", "model": model},
    )
    assert first.status_code == 200 and secret in first.text, first.text

    # B now admits only its office network; the session in A, from elsewhere, cannot reach it.
    pair = await client.post("/v1/me/switch-tenant", headers=owner.headers, json={"tenant_id": b})
    assert pair.status_code == 200, pair.text
    in_b = Account(owner.email, pair.json()["access_token"], "", owner.user_id, b).headers
    networks = {"enabled": True, "entries": [{"cidr": "198.51.100.7", "label": "Office"}]}
    async with at("198.51.100.7") as office:
        on = await office.put("/v1/security/networks", headers=in_b, json=networks)
        assert on.status_code == 200, on.text
    signed_in = await login(client, owner.email)
    assert signed_in.tenant_id == a
    in_a = signed_in.headers

    async def history(http: httpx.AsyncClient = client) -> list[str]:
        shown = await http.get("/v1/portfolio/intelligence/history", headers=in_a)
        assert shown.status_code == 200, shown.text
        assert (secret in shown.text) == any(q["id"] == first.json()["id"] for q in shown.json())
        return [q["question"] for q in shown.json()]

    assert await history() == []
    follow_up = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=in_a,
        json={"question": "And what should I do about it?", "model": model},
    )
    assert follow_up.status_code == 200, follow_up.text
    assert [m["role"] for m in sent[-1]] == ["system", "user"]
    assert not any("Acme Foods" in m["content"] for m in sent[-1])
    assert await history() == ["And what should I do about it?"]

    # From the office the session meets B's rules: both questions, and the first as memory.
    both = ["What is the Acme Foods overdraft?", "And what should I do about it?"]
    async with at("198.51.100.7") as office:
        assert await history(office) == both
        again = await office.post(
            "/v1/portfolio/intelligence/ask",
            headers=in_a,
            json={"question": "Anything else?", "model": model},
        )
        assert again.status_code == 200, again.text
        assert any(secret in m["content"] for m in sent[-1][1:])
        off = await office.put("/v1/security/networks", headers=in_b, json={"enabled": False})
        assert off.status_code == 200, off.text
    # B's rules off again: everywhere.
    assert await history() == [*both, "Anything else?"]
    cleared = await client.delete("/v1/portfolio/intelligence/history", headers=in_a)
    assert cleared.status_code == 204
    assert await history() == []


async def test_kept_answers_and_names_read_as_the_asker_may_see_them_now(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    monkeypatch: pytest.MonkeyPatch,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    company = str(owner.tenant_id)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    saved = await client.put(
        f"/v1/portfolio/companies/{company}/ai/openai",
        headers=owner.headers,
        json={"model": "gpt-4o-mini", "apiKey": "sk-test-key-1234"},
    )
    assert saved.status_code == 200, saved.text
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "quiet-ravi"},
        json={"name": "Ravi 98111 79142", "phone": "+919811179142"},
    )
    assert made.status_code == 201, made.text
    async with admin_engine.begin() as connection:
        await connection.execute(
            text("UPDATE leads SET last_activity_at = now() - interval '5 days' WHERE id = :id"),
            {"id": int(made.json()["id"])},
        )

    sent: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        deals = re.search(r"\[(F\d+)\] [^\n]* open deals: ", body["messages"][0]["content"])
        assert deals, body["messages"][0]["content"]
        if len(sent) > 1:
            return _chat(
                f"Sales were ₹3.7L from 2 won deals [{deals.group(1)}]. Call Ravi 98111 79142."
            )
        return _chat(
            f"Open deals are worth ₹18.2L [{deals.group(1)}]: New 1,602,799.5;"
            " customers owe ₹45,000. Call Ravi 98111 79142."
        )

    provider_transport(monkeypatch, respond)
    model = f"{company}:openai"
    asked = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=admin,
        json={"question": "How is the pipeline?", "model": model},
    )
    assert asked.status_code == 200, asked.text
    assert "worth ₹0" in asked.json()["sources"][0]["text"]

    # Deal value and Phone hidden later: the model was given them, and its words can't be read
    # field by field (a bare figure), so the kept answer and what it cited are not shown.
    listed = await client.get("/v1/field-access", headers=owner.headers)
    role = next(r["id"] for r in listed.json()["roles"] if r["name"] == "admin")
    put = await client.put(
        f"/v1/field-access/{role}",
        headers=owner.headers,
        json={"fields": {"phone": "hidden", "amount": "hidden"}},
    )
    assert put.status_code == 200, put.text
    [kept] = (await client.get("/v1/portfolio/intelligence/history", headers=admin)).json()
    assert kept["answer"] == ASK_AGAIN and kept["sources"] == [] and kept["grounded"]

    # A follow-up gives the model the earlier answer as it reads now, not as it was stored.
    again = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=admin,
        json={"question": "And now?", "model": model},
    )
    assert again.status_code == 200, again.text
    earlier = sent[1]["messages"][2]
    assert earlier == {"role": "assistant", "content": ASK_AGAIN}
    # Asked with the same access as now, an answer reads as given: the books' figure in a
    # sentence about deals stays; a phone hidden from them reads as hidden.
    newer = (await client.get("/v1/portfolio/intelligence/history", headers=admin)).json()[1]
    assert newer["answer"].startswith("Sales were ₹3.7L from 2 won deals [F")
    assert newer["answer"].endswith("Call Ravi (phone hidden).")

    # The Portfolio's quiet leads name a lead as the CRM shows it to them.
    crm = (await client.get("/v1/portfolio/summary", headers=admin)).json()["companies"][0]["crm"]
    assert [lead["name"] for lead in crm["quietList"]] == ["Ravi (phone hidden)"]
    mine = (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()
    assert [lead["name"] for lead in mine["companies"][0]["crm"]["quietList"]] == [
        "Ravi 98111 79142"
    ]


async def test_a_plan_fact_reads_without_deal_value_for_a_role_that_hides_it(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    company = str(owner.tenant_id)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    saved = await client.put(
        f"/v1/portfolio/companies/{company}/ai/openai",
        headers=owner.headers,
        json={"model": "gpt-4o-mini", "apiKey": "sk-test-key-1234"},
    )
    assert saved.status_code == 200, saved.text
    plan = (
        "Plan · won-not-invoiced · 2027-01-07",
        "Plan to 7 Jan 2027: Invoice every won deal within a day of winning it."
        " On 8 Dec 2026 won but not invoiced was ₹2.4L; the target is ₹0.",
    )
    owes = ("Kavita Stores", "Kavita Stores owes ₹45,000 and pays on the 20th.")
    for title, body in (plan, owes):
        added = await client.post(
            "/v1/portfolio/knowledge",
            headers=owner.headers,
            json={"companyId": company, "kind": "fact", "title": title, "body": body},
        )
        assert added.status_code == 201, added.text
    listed = await client.get("/v1/field-access", headers=owner.headers)
    role = next(r["id"] for r in listed.json()["roles"] if r["name"] == "admin")
    put = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"amount": "hidden"}}
    )
    assert put.status_code == 200, put.text

    async def facts(who: dict[str, str]) -> dict[str, str]:
        shown = await client.get("/v1/portfolio/knowledge", headers=who)
        assert shown.status_code == 200, shown.text
        return {item["title"]: item["body"] for item in shown.json() if item["kind"] == "fact"}

    # The plan keeps its title (the Advisor finds it by it); its deal value reads as hidden.
    hidden_plan = plan[1].replace("₹2.4L", "₹ (hidden)")
    assert await facts(admin) == {plan[0]: hidden_plan, owes[0]: owes[1]}
    assert await facts(owner.headers) == dict((plan, owes))

    # The model is given the fact as the asker may read it.
    sent: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["messages"][0]["content"])
        return _chat("Invoice every won deal within a day.")

    provider_transport(monkeypatch, respond)
    asked = await client.post(
        "/v1/portfolio/intelligence/ask",
        headers=admin,
        json={"question": "What is our plan?", "model": f"{company}:openai"},
    )
    assert asked.status_code == 200, asked.text
    assert hidden_plan in sent[0] and "₹2.4L" not in sent[0] and owes[1] in sent[0]
