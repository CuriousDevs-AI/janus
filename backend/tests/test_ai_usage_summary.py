"""AI Usage & Cost counts every call of the month, not a page of them, and shows the budgets."""

from decimal import Decimal

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import signup


async def test_a_busy_month_is_counted_in_full_with_its_budgets(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    async with admin_engine.begin() as db:
        tenant = await db.scalar(
            text(
                "SELECT m.tenant_id FROM memberships m JOIN users u ON u.id = m.user_id"
                " WHERE u.email = 'owner@example.com'"
            )
        )
        # An old call that must not count, then 130 calls this month.
        await db.execute(
            text(
                "INSERT INTO ai_usage (tenant_id, provider, model, feature, status, cost_usd,"
                " created_at) VALUES (:t, 'groq', 'llama', 'chat_suggest', 'succeeded', 9,"
                " now() - interval '70 days')"
            ),
            {"t": tenant},
        )
        await db.execute(
            text(
                "INSERT INTO ai_usage (tenant_id, provider, model, feature, status, input_tokens,"
                " output_tokens, cost_usd, created_at) SELECT :t, 'groq', 'llama', 'chat_suggest',"
                " 'succeeded', 10, 5, 0.01, now() FROM generate_series(1, 130)"
            ),
            {"t": tenant},
        )
    got = await client.get("/v1/ai/usage/summary", headers=owner.headers)
    assert got.status_code == 200, got.text
    s = got.json()
    assert s["calls"] == 130 and s["tokens"] == 130 * 15
    assert Decimal(s["costUsd"]) == Decimal("1.30")
    assert s["byFeature"][0]["name"] == "Reply suggestions in Chats"
    chats = next(b for b in s["budgets"] if b["name"] == "AI help in chats")
    assert Decimal(chats["spentUsd"]) == Decimal("1.30")
    assert len(s["recent"]) == 25
    newest = await client.get("/v1/ai/usage?limit=1&order=newest", headers=owner.headers)
    assert newest.json()[0]["id"] == s["recent"][0]["id"]


async def test_quality_scores_every_feature_from_counts_and_feedback(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    from tests.helpers import accept_new, invite

    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    async with admin_engine.begin() as db:
        tenant = await db.scalar(text("SELECT id FROM tenants ORDER BY id DESC LIMIT 1"))
        await db.execute(
            text(
                "INSERT INTO ai_usage (tenant_id, provider, model, feature, status, latency_ms)"
                " SELECT :t, 'groq', 'llama', 'crm_assistant',"
                " CASE WHEN n <= 9 THEN 'succeeded' ELSE 'failed' END, n * 100"
                " FROM generate_series(1, 10) n"
            ),
            {"t": tenant},
        )
    for helpful in (True, True, False):
        said = await client.post(
            "/v1/ai/feedback", headers=rep, json={"feature": "crm_assistant", "helpful": helpful}
        )
        assert said.status_code == 204, said.text
    bad = await client.post("/v1/ai/feedback", headers=rep, json={"feature": "x", "helpful": True})
    assert bad.status_code == 422
    # Company-wide scores are for whoever manages the AI.
    assert (await client.get("/v1/ai/quality", headers=rep)).status_code == 403
    q = (await client.get("/v1/ai/quality", headers=owner.headers)).json()
    crm = next(f for f in q["features"] if f["feature"] == "crm_assistant")
    assert (crm["calls"], crm["failed"], crm["helpful"], crm["notHelpful"]) == (10, 1, 2, 1)
    assert crm["medianMs"] == 500


async def test_ai_dashboard_company_figures_need_ai_manage_but_own_answers_do_not(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """The AI Dashboard opens for everyone; only its company-wide figures are for ai:manage."""
    from tests.helpers import accept_new, invite

    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    for path in ("/v1/ai/quality", "/v1/ai/usage/summary", "/v1/ai/usage"):
        assert (await client.get(path, headers=rep)).status_code == 403, path
        assert (await client.get(path, headers=owner.headers)).status_code == 200, path
    # The rep's own part: their saved answers and their Helpful? verdicts.
    assert (await client.get("/v1/ai/chats/crm-sales", headers=rep)).status_code == 200
    said = await client.post(
        "/v1/ai/feedback", headers=rep, json={"feature": "crm_assistant", "helpful": True}
    )
    assert said.status_code == 204, said.text
