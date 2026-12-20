"""Migration 0575: tasks Janus withdrew before it audited withdrawals are listed and reopenable
again, and a task a person cancelled and deleted stays deleted (T-crm-sales-168, -160)."""

import importlib.util
from pathlib import Path
from types import ModuleType

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import signup
from tests.test_crm_daily_flows import _lead


def _migration() -> ModuleType:
    path = Path(__file__).parents[1] / "migrations/versions/0575_older_withdrawn_tasks_marked.py"
    spec = importlib.util.spec_from_file_location("m0575", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _outcomes(admin_engine: AsyncEngine, tenant_id: int) -> dict[str, str]:
    async with admin_engine.connect() as db:
        rows = await db.execute(
            text(
                "SELECT subject, outcome FROM crm_activities WHERE tenant_id = :t AND subject > ''"
                " AND kind <> 'note'"
            ),
            {"t": tenant_id},
        )
        return {str(r[0]): str(r[1]) for r in rows}


async def test_older_withdrawals_are_marked_and_tasks_people_deleted_are_not(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    h, t = owner.headers, owner.tenant_id
    lead = int((await _lead(client, h, "old-1", "9000000601"))["id"])
    noted = int((await _lead(client, h, "old-2", "9000000602"))["id"])

    async def old(subject: str, note: str, lead_id: int | None, source: str, ago: str) -> int:
        """A task as the code of then left it, withdrawn or deleted `ago`."""
        async with admin_engine.begin() as db:
            return int(
                await db.scalar(
                    text(
                        "INSERT INTO crm_activities (tenant_id, kind, subject, lead_id, source,"
                        " owner_id, outcome, outcome_note, deleted_at)"
                        " VALUES (:t, 'call', :s, :l, :src, :o, 'cancelled', :n,"
                        " now() - CAST(CAST(:ago AS text) AS interval)) RETURNING id"
                    ),
                    {
                        "t": t,
                        "s": subject,
                        "l": lead_id,
                        "src": source,
                        "o": owner.user_id,
                        "n": note,
                        "ago": ago,
                    },
                )
            )

    async def audit(action: str, details: str, ago: str) -> None:
        async with admin_engine.begin() as db:
            await db.execute(
                text(
                    "INSERT INTO audit_log (tenant_id, user_id, action, details, created_at)"
                    " VALUES (:t, :u, :a, CAST(:d AS jsonb),"
                    " now() - CAST(CAST(:ago AS text) AS interval))"
                ),
                {"t": t, "u": owner.user_id, "a": action, "d": details, "ago": ago},
            )

    won = await old("won", "Deal won.", lead, "follow_up", "20 days")
    await old("lost", "Lead lost.", lead, "sequence", "20 days")
    await old("converted", "Lead converted to a deal.", lead, "ai", "20 days")
    # A note withdrew an automation's call, with the note's own words as the reason.
    await old("noted", "Spoke to him, wants a quote", noted, "automation", "18 days")
    await audit("lead.followed_up", f'{{"lead_id": {noted}, "next": ""}}', "18 days 1 second")
    # Its lead was deleted long after the withdrawal.
    await old("lead gone since", "Deal lost.", None, "follow_up", "17 days")

    # Deleted by a person, one by one, in bulk, or with their lead: the note proves nothing.
    one = await old("deleted", "Deal won.", lead, "follow_up", "16 days")
    await audit("activity.deleted", f'{{"activity_id": {one}}}', "16 days")
    many = await old("bulk deleted", "Deal won.", lead, "automation", "15 days")
    await audit("activity.bulk_delete", f'{{"ids": [{many}], "done": 1}}', "15 days")
    await old("went with its lead", "Lead lost.", None, "follow_up", "14 days")
    await audit("lead.deleted", '{"lead_id": 1}', "14 days")
    await old("written by hand", "Deal won.", lead, "manual", "13 days")
    await old("other words", "Customer busy", noted, "automation", "12 days")
    # Withdrawn later, named by an audit row: 0574's.
    named = await old("named", "Deal won.", lead, "follow_up", "5 days")
    await audit("activity.withdrawn", f'{{"ids": "{named}", "why": "Deal won."}}', "5 days")
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_activities SET outcome = 'withdrawn' WHERE id = :i"), {"i": named}
        )
    before = await _outcomes(admin_engine, t)

    module = _migration()
    marked = {"won", "lost", "converted", "noted", "lead gone since"}
    for _ in range(2):  # Running it again changes nothing.
        async with admin_engine.begin() as db:
            await db.execute(text(module.MARK))
        after = await _outcomes(admin_engine, t)
        assert {s for s, outcome in after.items() if outcome == "withdrawn"} == marked | {"named"}

    gone = (await client.get("/v1/activities?bucket=withdrawn&scope=all", headers=h)).json()
    assert {a["subject"] for a in gone} == marked | {"named"}
    back = await client.post(f"/v1/activities/{won}/reopen", headers=h)
    assert back.status_code == 200, back.text
    assert (await client.post(f"/v1/activities/{one}/reopen", headers=h)).status_code == 404

    # Back down: the tasks 0574 marked stay marked, the rest are as they were.
    async with admin_engine.begin() as db:
        await db.execute(text(module.UNMARK))
    down = await _outcomes(admin_engine, t)
    assert {**down, "won": "cancelled"} == before
