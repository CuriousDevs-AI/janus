"""Phase 2, activities: logged work is done, links follow visibility, reminders are sent once and
move with the due time, automation tasks are made once and assigned, analysis comes from the
database (docs/plans/crm-sales-readiness.md)."""

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.business.engine import Record, Runner, StepCall, _create_activity
from janus_api.core.db import session_factory
from janus_api.core.tenancy import set_context
from janus_api.crm.reminders import run_once as remind_once
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _at(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


async def _lead(client: httpx.AsyncClient, owner: Account, key: str) -> dict:
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": key},
        json={"name": f"Buyer {key}", "phone": f"90011{abs(hash(key)) % 100000:05d}"},
    )
    assert made.status_code in (200, 201), made.text
    return dict(made.json())


async def test_logged_work_is_done_and_planned_work_is_open(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "logged-1")
    base = {"leadId": lead["id"], "contactId": lead["customerId"]}

    call = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            **base,
            "kind": "call",
            "subject": "Called about rates",
            "done": True,
            "outcome": "connected",
            "dueAt": _at(-2),
        },
    )
    assert call.status_code == 201, call.text
    assert call.json()["completedAt"] is not None

    note = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={**base, "kind": "note", "subject": "Prefers WhatsApp"},
    )
    assert note.json()["completedAt"] is not None

    planned = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            **base,
            "kind": "meeting",
            "subject": "Site visit",
            "dueAt": _at(30),
            "location": "Bhiwandi warehouse",
        },
    )
    assert planned.json()["completedAt"] is None
    assert planned.json()["location"] == "Bhiwandi warehouse"


async def test_activities_link_only_to_what_the_person_may_see(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, owner, "linked-1")
    claimed = await client.post(f"/v1/leads/{lead['id']}/claim", headers=owner.headers)
    assert claimed.status_code in (200, 409), claimed.text
    sneaky = await client.post(
        "/v1/activities",
        headers=rep,
        json={
            "kind": "call",
            "subject": "x",
            "leadId": lead["id"],
            "contactId": lead["customerId"],
        },
    )
    assert sneaky.status_code == 404


async def test_a_list_says_how_many_match_in_all_whatever_page_scope_or_workspace(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, owner, "count-1")
    theirs = await client.post(
        "/v1/leads",
        headers={**rep, "Idempotency-Key": "count-2"},
        json={"name": "Buyer count-2", "phone": "9001100902"},
    )
    assert theirs.status_code == 201, theirs.text

    async def log_calls(who: dict[str, str], on: dict, n: int) -> list[str]:
        ids = []
        for i in range(n):
            made = await client.post(
                "/v1/activities",
                headers=who,
                json={
                    "kind": "call",
                    "subject": f"Call {i}",
                    "leadId": on["id"],
                    "contactId": on["customerId"],
                    "done": True,
                },
            )
            assert made.status_code == 201, made.text
            ids.append(made.json()["id"])
        return ids

    mine = await log_calls(owner.headers, lead, 7)
    rep_calls = await log_calls(rep, theirs.json(), 3)

    async def walk(who: dict[str, str], **query: str) -> tuple[int, list[str]]:
        """Every page of the done list, three at a time; each page says the same total."""
        totals, ids, cursor = set(), [], None
        while True:
            params = {**query, "bucket": "done", "limit": "3"}
            if cursor:
                params["cursor"] = cursor
            got = await client.get("/v1/activities", headers=who, params=params)
            assert got.status_code == 200, got.text
            totals.add(int(got.headers["x-total-count"]))
            ids += [row["id"] for row in got.json()]
            if len(got.json()) < 3:
                break
            cursor = f"{got.json()[-1]['completedAt']},{got.json()[-1]['id']}"
        assert len(totals) == 1, totals
        return totals.pop(), ids

    contact = lead["customerId"]
    calls = {"contact_id": contact, "kind": "call", "scope": "all"}
    assert await walk(owner.headers, **calls) == (7, mine[::-1])
    assert (await walk(owner.headers, scope="all"))[0] == 10
    assert await walk(rep, scope="all") == (3, rep_calls[::-1])
    assert await walk(rep, contact_id=contact, scope="all") == (0, [])
    assert (await walk(owner.headers, q="Call 1", scope="all"))[0] == 2

    # A task in a workspace the rep is not a member of leaves the rep's list and its total.
    exports = (
        await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    ).json()["id"]
    member = await accept_new(client, await invite(client, mailbox, owner, "rep2@example.com"))
    member_id = (await client.get("/v1/me", headers=member)).json()["user"]["id"]
    await client.post(
        f"/v1/crm-workspaces/{exports}/members", headers=owner.headers, json={"userId": member_id}
    )
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_activities SET crm_id = :c WHERE id = :a"),
            {"c": int(exports), "a": int(rep_calls[0])},
        )
    assert await walk(rep, scope="mine") == (2, rep_calls[:0:-1])
    assert (await walk(owner.headers, scope="all"))[0] == 10

    # The task of a recorded browser call is the call itself on the customer's Calls card.
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO call_recordings (tenant_id, activity_id, source)"
                " SELECT tenant_id, id, 'browser' FROM crm_activities WHERE id = :a"
            ),
            {"a": int(mine[0])},
        )
    assert await walk(owner.headers, **calls, browser_calls="false") == (6, mine[:0:-1])
    assert (await walk(owner.headers, contact_id=contact, scope="all"))[0] == 7


async def test_reminders_are_checked_move_with_the_due_time_and_go_once(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "remind-1")
    base = {
        "kind": "call",
        "subject": "Call back",
        "leadId": lead["id"],
        "contactId": lead["customerId"],
    }

    after = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={**base, "dueAt": _at(1), "remindAt": _at(2)},
    )
    assert after.status_code == 422 and after.json()["error"]["code"] == "reminder_after_due"
    undated = await client.post(
        "/v1/activities", headers=owner.headers, json={**base, "remindAt": _at(1)}
    )
    assert undated.json()["error"]["code"] == "reminder_needs_due"

    made = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={**base, "dueAt": _at(1), "remindAt": _at(0.75)},
    )
    assert made.status_code == 201, made.text
    activity_id = int(made.json()["id"])

    # Moved a day later: the reminder moves a day too.
    moved = await client.post(
        f"/v1/activities/{activity_id}/reschedule",
        headers=owner.headers,
        json={"dueAt": _at(25), "allDay": False},
    )
    assert moved.status_code == 200, moved.text
    remind = datetime.fromisoformat(moved.json()["remindAt"])
    assert abs((remind - datetime.now(UTC)).total_seconds() - 24.75 * 3600) < 120

    # Make it due now; the worker sends it once.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_activities SET remind_at = now() - interval '1 minute' WHERE id = :i"),
            {"i": activity_id},
        )
    assert await remind_once(worker)
    assert not await remind_once(worker)
    async with admin_engine.connect() as db:
        sent = await db.scalar(
            text("SELECT reminded_at IS NOT NULL FROM crm_activities WHERE id = :i"),
            {"i": activity_id},
        )
    assert sent


async def test_an_automation_task_is_made_once_and_is_on_someones_list(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "auto-1")
    run = SimpleNamespace(
        id=777, tenant_id=owner.tenant_id, workflow_id=None, event={"lead_id": int(lead["id"])}
    )
    who = Runner(owner.user_id, {"leads:write"})
    config = {"activityType": "call", "subject": "Welcome call", "dueInDays": 1}
    for _ in range(2):
        async with session_factory()() as db, db.begin():
            await set_context(db, tenant_id=owner.tenant_id, user_id=owner.user_id)
            # Step handlers take one call; the same key twice is the same step of the same run.
            call = StepCall(
                run=run,  # type: ignore[arg-type]
                key="wf:777:0",
                config=config,
                record=Record(refs={"lead_id": int(lead["id"])}),
                who=who,
            )
            await _create_activity(db, call)
    async with admin_engine.connect() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT assigned_to, source, due_at IS NOT NULL FROM crm_activities"
                    " WHERE tenant_id = :t AND lead_id = :l"
                ),
                {"t": owner.tenant_id, "l": int(lead["id"])},
            )
        ).all()
    assert len(rows) == 1
    assert rows[0][0] is not None and rows[0][1] == "automation" and rows[0][2]

    # The lead's next follow-up is the task's India date, as for a task made on screen, and
    # completing the task clears it again.
    async with admin_engine.connect() as db:
        task_id, due_day = (
            await db.execute(
                text(
                    "SELECT id, (due_at AT TIME ZONE 'Asia/Kolkata')::date FROM crm_activities"
                    " WHERE tenant_id = :t AND lead_id = :l"
                ),
                {"t": owner.tenant_id, "l": int(lead["id"])},
            )
        ).one()
    seen = (await client.get(f"/v1/leads/{lead['id']}", headers=owner.headers)).json()
    assert seen["nextFollowUpOn"] == due_day.isoformat()
    done = await client.post(
        f"/v1/activities/{task_id}/complete", headers=owner.headers, json={"outcome": "connected"}
    )
    assert done.status_code == 200, done.text
    seen = (await client.get(f"/v1/leads/{lead['id']}", headers=owner.headers)).json()
    assert seen["nextFollowUpOn"] is None


async def test_analysis_is_counted_by_the_database(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "analysis-1")
    base = {"leadId": lead["id"], "contactId": lead["customerId"]}
    done = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={**base, "kind": "call", "subject": "Due earlier", "dueAt": _at(-3)},
    )
    await client.post(
        f"/v1/activities/{done.json()['id']}/complete",
        headers=owner.headers,
        json={"outcome": "connected"},
    )
    await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={**base, "kind": "task", "subject": "Missed", "dueAt": _at(-50)},
    )
    figures = (
        await client.get("/v1/activities/analysis?scope=mine&days=30", headers=owner.headers)
    ).json()
    assert figures["due"] == 2 and figures["missed"] == 1
    assert figures["doneOnTime"] + figures["doneLate"] == 1
    assert figures["callsConnected"] == 1 and figures["completionPct"] == 50


async def test_history_says_what_happened_in_words(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, owner, "history-1")
    made = (
        await client.post(
            "/v1/activities",
            headers=owner.headers,
            json={
                "kind": "call",
                "subject": "Call back",
                "leadId": lead["id"],
                "contactId": lead["customerId"],
                "dueAt": _at(2),
            },
        )
    ).json()
    path = f"/v1/activities/{made['id']}"
    await client.patch(path, headers=owner.headers, json={"priority": "high"})
    # The edit form sends every field: saved unchanged, nothing is recorded; with only the date
    # moved, only that.
    task = (await client.get(path, headers=owner.headers)).json()
    sent = ("subject", "description", "outcome", "durationSeconds", "dueAt", "allDay")
    form = {k: task[k] for k in (*sent, "priority", "location", "remindAt")}
    for body in (form, {**form, "dueAt": _at(5)}):
        saved = await client.patch(path, headers=owner.headers, json=body)
        assert saved.status_code == 200, saved.text
    await client.post(
        f"{path}/reschedule", headers=owner.headers, json={"dueAt": _at(26), "allDay": False}
    )
    await client.post(f"{path}/complete", headers=owner.headers, json={"outcome": "connected"})
    texts = [h["text"] for h in (await client.get(f"{path}/history", headers=owner.headers)).json()]
    assert texts == [
        "Marked done (connected)",
        texts[1],
        "Changed due time",
        "Changed priority",
        "Created",
    ]
    assert texts[1].startswith("Moved from ")
    # The audit log says what changed in words.
    trail = (await client.get("/v1/audit/events?area=sales", headers=owner.headers)).json()
    changed = [
        d["value"]
        for e in trail["events"]
        if e["action"] == "activity.updated"
        for d in e["details"]
        if d["label"] == "What changed"
    ]
    assert changed == ["due at", "priority"]
    assert (await client.get(f"{path}/history", headers=rep)).status_code == 404


async def test_morning_summary_goes_once_a_day_and_can_be_turned_off(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    from janus_api.crm.morning import compose
    from janus_api.crm.morning import run_once as morning_once

    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "morning-1")
    await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "call",
            "subject": "Overdue call",
            "leadId": lead["id"],
            "contactId": lead["customerId"],
            "dueAt": _at(-30),
        },
    )
    subject, body = compose("Asha Rao", 1, 2, [("Overdue call", "Buyer", None, False)])
    assert subject == "Your day: 2 due today, 1 overdue"
    assert body.startswith("Good morning Asha,") and "- Overdue call (Buyer)" in body

    off = await client.put(
        "/v1/activities/morning-summary", headers=owner.headers, json={"enabled": False}
    )
    assert off.json() == {"enabled": False}
    assert not await morning_once(worker)  # turned off: nothing to send

    await client.put(
        "/v1/activities/morning-summary", headers=owner.headers, json={"enabled": True}
    )
    async with admin_engine.connect() as db:
        after_930 = await db.scalar(
            text("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::time >= time '09:30'")
        )
    if not after_930:
        assert not await morning_once(worker)  # before 9:30 India time nobody is due
        # Send it as the worker would after 9:30, so the sending path is checked at any hour.
        from janus_api.crm.morning import send

        claim = SimpleNamespace(
            tenant_id=owner.tenant_id, user_id=owner.user_id, email="o@example.com", name="Owner"
        )
        async with worker() as db, db.begin():
            await send(db, claim)
    else:
        assert await morning_once(worker)
    assert not await morning_once(worker)  # once a day
    async with admin_engine.connect() as db:
        sent = await db.scalar(
            text(
                "SELECT last_sent_on = (now() AT TIME ZONE 'Asia/Kolkata')::date"
                " FROM crm_activity_digests WHERE user_id = :u"
            ),
            {"u": owner.user_id},
        )
    assert sent


async def test_reassigning_a_lead_hands_over_every_task_of_the_previous_owner(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    """Automation, AI and hand-made tasks of the previous owner go to the new one; a task given to
    someone else stays; taking the lead from its owner keeps the tasks where they are."""
    owner = await signup(client, mailbox)
    people = ("asha@example.com", "ravi@example.com", "meera@example.com")
    for address in people:
        await accept_new(client, await invite(client, mailbox, owner, address))
    async with admin_engine.connect() as db:
        rows = await db.execute(
            text("SELECT email, id FROM users WHERE email = ANY(:people)"),
            {"people": list(people)},
        )
        ids = {str(r[0]): int(r[1]) for r in rows}
    asha, ravi, meera = (ids[address] for address in people)
    lead = await _lead(client, owner, "hand-over-1")

    async def assign(to: int | None) -> None:
        sent = await client.post(
            "/v1/leads/assign",
            headers=owner.headers,
            json={"leadIds": [lead["id"]], "ownerId": str(to) if to else None},
        )
        assert sent.status_code == 200, sent.text

    async def holders() -> dict[str, int]:
        async with admin_engine.connect() as db:
            rows = await db.execute(
                text(
                    "SELECT subject, assigned_to FROM crm_activities"
                    " WHERE lead_id = :id AND subject IN ('automation', 'ai', 'manual')"
                ),
                {"id": int(lead["id"])},
            )
            return {str(r[0]): int(r[1]) for r in rows}

    await assign(asha)
    async with admin_engine.begin() as db:
        for source, assignee in (("automation", asha), ("ai", asha), ("manual", meera)):
            await db.execute(
                text(
                    "INSERT INTO crm_activities (tenant_id, kind, subject, lead_id, source,"
                    " assigned_to) SELECT tenant_id, 'call', :source, id, :source, :who"
                    " FROM leads WHERE id = :id"
                ),
                {"source": source, "who": assignee, "id": int(lead["id"])},
            )
    await assign(ravi)
    assert await holders() == {"automation": ravi, "ai": ravi, "manual": meera}
    await assign(None)
    assert await holders() == {"automation": ravi, "ai": ravi, "manual": meera}


async def test_converting_a_lead_moves_its_tasks_to_the_deal_and_withdraws_its_reminders(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "convert-1")
    planned = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "meeting",
            "subject": "Site visit",
            "leadId": lead["id"],
            "contactId": lead["customerId"],
            "dueAt": _at(30),
        },
    )
    assert planned.status_code == 201, planned.text
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO crm_activities (tenant_id, kind, subject, lead_id, source)"
                " SELECT tenant_id, 'task', 'Reminder: no activity yet', id, 'automation'"
                " FROM leads WHERE id = :id"
            ),
            {"id": int(lead["id"])},
        )
    made = await client.post(
        f"/v1/leads/{lead['id']}/deal",
        headers=owner.headers,
        json={"name": "Site order", "amount": "5000", "stage": "new"},
    )
    assert made.status_code == 200, made.text

    on_deal = await client.get(
        "/v1/activities",
        params={"scope": "all", "deal_id": made.json()["id"]},
        headers=owner.headers,
    )
    assert [a["subject"] for a in on_deal.json()] == ["Site visit"]
    async with admin_engine.connect() as db:
        reminder = (
            await db.execute(
                text(
                    "SELECT deleted_at IS NOT NULL, outcome FROM crm_activities"
                    " WHERE subject = 'Reminder: no activity yet'"
                )
            )
        ).one()
    assert tuple(reminder) == (True, "withdrawn")
