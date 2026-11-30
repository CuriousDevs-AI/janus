"""Lead scores stay current: what happens on a lead asks the worker to rescore it, the page shows
the stored score, and rescoring every lead is an admin's background job."""

import os
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.crm.background import run_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _drain(worker: async_sessionmaker[AsyncSession]) -> None:
    for _ in range(50):
        if not await run_once(worker):
            return
    raise AssertionError("The worker never ran out of CRM jobs")


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], key: str) -> dict:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": key},
        json={"name": f"Buyer {key}", "phone": f"90022{abs(hash(key)) % 100000:05d}"},
    )
    assert made.status_code in (200, 201), made.text
    return dict(made.json())


async def _waiting(admin_engine: AsyncEngine, lead_id: str) -> int:
    async with admin_engine.begin() as db:
        return int(
            await db.scalar(
                text("SELECT count(*) FROM crm_jobs WHERE kind = 'lead_score' AND ref_id = :id"),
                {"id": int(lead_id)},
            )
            or 0
        )


async def test_events_on_a_lead_rescore_it_in_the_background(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "s1")
    first = (await client.get(f"/v1/leads/{lead['id']}/score", headers=owner.headers)).json()
    assert "signal:note" not in first["factors"] and "stage" not in first["factors"]
    assert first["grade"] in ("hot", "warm", "cold") and first["reasons"]

    # Two notes in a row: one waiting job, not two.
    for body in ("Called, wants a quote", "Sent the price list"):
        added = await client.post(
            f"/v1/leads/{lead['id']}/notes", headers=owner.headers, json={"body": body}
        )
        assert added.status_code in (200, 201), added.text
    assert await _waiting(admin_engine, lead["id"]) == 1
    # Until the worker runs, the page shows the stored score.
    shown = (await client.get(f"/v1/leads/{lead['id']}/score", headers=owner.headers)).json()
    assert shown == first

    await _drain(worker)
    assert await _waiting(admin_engine, lead["id"]) == 0
    fresh = (await client.get(f"/v1/leads/{lead['id']}/score", headers=owner.headers)).json()
    # Two notes (2 points each), and the first note moved it from new to contacted.
    assert fresh["factors"]["signal:note"] == 4 and fresh["factors"]["stage"] == 5
    assert fresh["score"] > first["score"]

    # Logging a call and changing the stage ask again.
    call = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "leadId": lead["id"],
            "contactId": lead["customerId"],
            "kind": "call",
            "subject": "Discussed delivery",
            "done": True,
        },
    )
    assert call.status_code in (200, 201), call.text
    assert await _waiting(admin_engine, lead["id"]) == 1
    await _drain(worker)
    moved = await client.patch(
        f"/v1/leads/{lead['id']}", headers=owner.headers, json={"stage": "qualified"}
    )
    assert moved.status_code == 200, moved.text
    assert await _waiting(admin_engine, lead["id"]) == 1
    await _drain(worker)
    last = (await client.get(f"/v1/leads/{lead['id']}/score", headers=owner.headers)).json()
    assert last["factors"]["signal:call"] >= 4 and last["factors"]["stage"] == 10


async def test_rescoring_every_lead_is_for_admins_and_runs_in_the_background(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    leads = [await _lead(client, owner.headers, f"all-{i}") for i in range(3)]
    assert (await client.post("/v1/leads/score-all", headers=rep)).status_code == 403

    asked = await client.post("/v1/leads/score-all", headers=owner.headers)
    assert asked.status_code == 202, asked.text
    assert asked.json() == {"queued": 3}
    async with admin_engine.begin() as db:
        assert await db.scalar(text("SELECT count(*) FROM crm_lead_scores")) == 0
    await _drain(worker)
    async with admin_engine.begin() as db:
        scored = await db.scalar(text("SELECT count(*) FROM crm_lead_scores"))
        waiting = await db.scalar(text("SELECT count(*) FROM crm_jobs"))
    assert scored == len(leads) and waiting == 0


async def test_scores_a_day_old_are_refreshed_without_any_event(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "old-1")
    noted = await client.post(
        f"/v1/leads/{lead['id']}/notes", headers=owner.headers, json={"body": "Wants a price"}
    )
    assert noted.status_code in (200, 201), noted.text
    await _drain(worker)
    await client.get(f"/v1/leads/{lead['id']}/score", headers=owner.headers)
    async with admin_engine.begin() as db:
        # Quiet for twenty days, scored the day before yesterday.
        await db.execute(
            text("UPDATE leads SET last_activity_at = now() - interval '20 days' WHERE id = :id"),
            {"id": int(lead["id"])},
        )
        await db.execute(
            text("UPDATE crm_lead_scores SET calculated_at = now() - interval '2 days'")
        )
    async with worker() as db, db.begin():
        await db.execute(text("SELECT public.enqueue_crm_sweeps()"))
    assert await _waiting(admin_engine, lead["id"]) == 1
    await _drain(worker)
    score = (await client.get(f"/v1/leads/{lead['id']}/score", headers=owner.headers)).json()
    # Quiet for 20 days: 6 days past the 14 before fading, over 30 days, so a fifth of the
    # note's 2 points are gone.
    assert score["factors"]["decay"] == -0.4
