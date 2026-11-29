"""Janus Intelligence chats are kept, and only the person who asked can read them."""

import os

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def test_a_chat_is_kept_for_its_asker_alone(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    asked = await client.post(
        "/v1/crm/analytics/assistant", headers=rep, json={"question": "Who are my top leads?"}
    )
    assert asked.status_code == 200, asked.text
    kept = await client.post(
        "/v1/ai/chats/hr-people",
        headers=rep,
        json={"question": "Who is on leave today?", "answer": "Nobody.", "meta": {"rows": []}},
    )
    assert kept.status_code == 204, kept.text

    mine = (await client.get("/v1/ai/chats/crm-sales", headers=rep)).json()
    assert [t["question"] for t in mine] == ["Who are my top leads?"]
    assert mine[0]["meta"]["mode"] == "rules"
    assert len((await client.get("/v1/ai/chats/hr-people", headers=rep)).json()) == 1

    # The owner, with every permission, sees none of it.
    for workspace in ("crm-sales", "hr-people"):
        theirs = await client.get(f"/v1/ai/chats/{workspace}", headers=owner.headers)
        assert theirs.status_code == 200 and theirs.json() == []

    # Nor can the app read it as the owner straight from the database.
    async with admin_engine.begin() as db:
        tenant, owner_id = (
            await db.execute(
                text(
                    "SELECT m.tenant_id, m.user_id FROM memberships m"
                    " JOIN users u ON u.id = m.user_id WHERE u.email = 'owner@example.com'"
                )
            )
        ).one()
    app = create_async_engine(os.environ["JANUS_DATABASE_URL"])
    try:
        async with app.begin() as db:
            await db.execute(text(f"SET LOCAL app.tenant_id = '{int(tenant)}'"))
            await db.execute(text(f"SET LOCAL app.user_id = '{int(owner_id)}'"))
            assert await db.scalar(text("SELECT count(*) FROM ai_messages")) == 0
            assert await db.scalar(text("SELECT count(*) FROM ai_conversations")) == 0
    finally:
        await app.dispose()

    assert (await client.delete("/v1/ai/chats/crm-sales", headers=rep)).status_code == 204
    assert (await client.get("/v1/ai/chats/crm-sales", headers=rep)).json() == []
    assert len((await client.get("/v1/ai/chats/hr-people", headers=rep)).json()) == 1
