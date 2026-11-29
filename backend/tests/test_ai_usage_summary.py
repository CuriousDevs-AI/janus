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
