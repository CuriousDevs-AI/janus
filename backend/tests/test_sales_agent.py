"""The Sales Morning Agent emails each salesperson their own list, from their own CRM."""

import os

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from janus_api.business.report_mail import run_once as report_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], name: str, phone: str) -> None:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": name},
        json={"name": name, "phone": phone, "source": "manual"},
    )
    assert made.status_code == 201, made.text


async def test_each_salesperson_gets_their_own_morning_list(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    await _lead(client, rep, "Ravi Textiles", "9000000701")
    await _lead(client, owner.headers, "Owner's Own Lead", "9000000702")

    preview = await client.get("/v1/business/agents/sales-agent/preview", headers=owner.headers)
    assert preview.status_code == 200, preview.text
    labels = [row["label"] for row in preview.json()["figures"]["rows"]]
    assert "New leads nobody has called" in labels

    members = (await client.get("/v1/members", headers=owner.headers)).json()
    rep_id = int(next(m["user_id"] for m in members if m["email"] == "rep@example.com"))
    made = await client.post(
        "/v1/business/reports/schedules",
        headers=owner.headers,
        json={"report": "sales-agent", "frequency": "daily", "recipients": [rep_id]},
    )
    assert made.status_code == 201, made.text
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE business_report_schedules SET next_due_at = now() - interval '1 minute'")
        )
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    try:
        assert await report_once(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()
    to, subject, body = mailbox.messages[-1]
    assert to == "rep@example.com" and subject.startswith("Your sales morning list")
    # The rep's own lead is on it; the owner's is not.
    assert "Ravi Textiles" in body and "Owner's Own Lead" not in body
    assert "New leads nobody has called" in body and "/dashboard?workspace=crm-sales" in body
    async with admin_engine.begin() as db:
        problem = await db.scalar(text("SELECT last_problem FROM business_report_schedules"))
    assert problem is None
