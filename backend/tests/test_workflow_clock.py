"""Workflows that start on their own, in the worker under its restricted login, with the clock moved
on: a lead or deal with no activity for N days (once per quiet stretch, again after it is touched
and goes quiet again), schedules (one run with the company's figures, or one per matching deal;
never the slot that was due before it was switched on, never twice), a lead's stage moving (from
any screen, through the database trigger), and each kept to the publisher's reach and company."""

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.business import automation_scan
from janus_api.core.security import now
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_workflow_crm import _drain, _flow, _lead, _runs, _sql, _step
from tests.test_workflow_reach_out import _deal, _move
from tests.test_workflow_runner import _company, _messages, worker

assert worker  # The worker's restricted login, shared with the runner tests.
IST = ZoneInfo("Asia/Kolkata")


class Clock:
    def __init__(self) -> None:
        self.at = now()

    def __call__(self) -> datetime:
        return self.at


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    moved = Clock()
    monkeypatch.setattr(automation_scan, "clock", moved)
    return moved


async def _scan(worker: async_sessionmaker[AsyncSession]) -> int:
    """Every due workflow, every batch, as the worker would over a few loops."""
    claimed = 0
    automation_scan._next_claim = 0.0
    while await automation_scan.scan_once(worker):
        claimed += 1
        automation_scan._next_claim = 0.0
    return claimed


def _tag(name: str) -> dict[str, Any]:
    return _step("tag", "add_tag", {"tagName": name})


async def test_a_quiet_lead_starts_its_workflow_once_per_quiet_stretch(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    clock: Clock,
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client, owner.headers, "Quiet leads", {"type": "lead_quiet", "days": 3}, [_tag("quiet")]
    )
    quiet = await _lead(client, owner, "quiet-1")
    lost = await _lead(client, owner, "quiet-2")
    waiting = await _lead(client, owner, "quiet-3")
    moved = await client.post(
        "/v1/leads/bulk-stage",
        headers=owner.headers,
        json={"leadIds": [lost["id"]], "stage": "lost", "lostCategory": "price"},
    )
    assert moved.status_code == 200, moved.text
    # A follow-up agreed for later: the lead is waiting for that day, not quiet.
    await _sql(
        admin_engine,
        "UPDATE leads SET next_follow_up_on = :day WHERE id = :id",
        day=(now() + timedelta(days=30)).date(),
        id=int(waiting["id"]),
    )
    start = clock.at
    clock.at = start + timedelta(days=2)
    assert await _scan(worker) == 1
    assert await _runs(client, owner.headers, workflow) == []

    clock.at = start + timedelta(days=4)
    assert await _scan(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["recordRef"] == {"lead_id": int(quiet["id"])}
    assert run["event"]["trigger"] == "lead_quiet" and run["event"]["quiet_since"]
    assert await _drain(worker) == 1
    assert (await _runs(client, owner.headers, workflow))[0]["status"] == "completed"

    # The same quiet stretch never starts it again.
    clock.at = start + timedelta(days=5)
    assert await _scan(worker) == 1
    assert len(await _runs(client, owner.headers, workflow)) == 1

    # Someone works the lead (a call on day 5): quiet again only three days after that.
    await _sql(
        admin_engine,
        "UPDATE leads SET last_activity_at = :at WHERE id = :id",
        at=start + timedelta(days=5),
        id=int(quiet["id"]),
    )
    clock.at = start + timedelta(days=7)
    assert await _scan(worker) == 1
    assert len(await _runs(client, owner.headers, workflow)) == 1
    clock.at = start + timedelta(days=8, minutes=30)
    assert await _scan(worker) == 1
    assert len(await _runs(client, owner.headers, workflow)) == 2

    # Tested on a record like any other trigger, keeping nothing.
    tested = await client.post(
        f"/v1/business/automations/{workflow}/test",
        headers=owner.headers,
        json={"recordType": "lead", "recordId": int(quiet["id"])},
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["steps"][0]["detail"] == "Would tag the lead “quiet”"


async def test_quiet_scans_keep_to_the_publishers_reach_and_company(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    clock: Clock,
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    workflow = await _flow(
        client, manager, "My quiet leads", {"type": "lead_quiet", "days": 2}, [_tag("nudge")]
    )
    mine = await _lead(client, owner, "reach-1")  # The Owner's: outside the manager's team.
    pool = await _lead(client, owner, "reach-2")
    await _sql(admin_engine, "UPDATE leads SET owner_id = NULL WHERE id = :id", id=int(pool["id"]))
    other = await signup(client, mailbox, "other@example.com")
    theirs = await _flow(
        client, other.headers, "Their quiet", {"type": "lead_quiet", "days": 2}, [_tag("x")]
    )
    their_lead = await _lead(client, other, "reach-3")

    clock.at = now() + timedelta(days=3)
    assert await _scan(worker) == 2
    runs = await _runs(client, manager, workflow)
    assert [r["recordRef"] for r in runs] == [{"lead_id": int(pool["id"])}], mine
    assert [r["recordRef"] for r in await _runs(client, other.headers, theirs)] == [
        {"lead_id": int(their_lead["id"])}
    ]
    # Runs of one company are not another's to see.
    seen = await client.get(f"/v1/business/automations/{workflow}/runs", headers=other.headers)
    assert seen.status_code == 404


async def test_a_quiet_deal_uses_its_last_touch_and_skips_closed_deals(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    clock: Clock,
) -> None:
    owner = await signup(client, mailbox)
    workflow = await _flow(
        client,
        owner.headers,
        "Stuck deals",
        {"type": "deal_quiet", "days": 5},
        [_step("tell", "notify_person", {"to": "owner", "title": "{{deal.name}} is stuck"})],
    )
    stuck = await _deal(client, owner.headers, "stuck-1")
    won = await _deal(client, owner.headers, "stuck-2")
    await _move(client, owner.headers, won, "won")
    clock.at = now() + timedelta(days=6)
    assert await _scan(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["recordRef"]["deal_id"] == int(stuck)
    assert await _drain(worker) == 1
    done = (await _runs(client, owner.headers, workflow))[0]
    assert done["steps"][0]["detail"] == "Told Owner: “Order stuck-1 is stuck”"


async def test_a_daily_schedule_runs_once_per_slot_with_the_companys_figures(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    clock: Clock,
) -> None:
    owner, space = await _company(client, mailbox)
    await _deal(client, owner.headers, "digest-1")
    workflow = await _flow(
        client,
        owner.headers,
        "Morning digest",
        {"type": "schedule", "frequency": "daily", "at": "09:00"},
        [
            _step(
                "post",
                "send_notification",
                {
                    "channel": "sales-floor",
                    "message": "Open deals: {{summary.open_deals}} worth "
                    "{{summary.pipeline_value}}; closing this week: {{summary.closing_this_week}}",
                },
                module="communication",
            )
        ],
    )
    # Switched on at 10 am: today's 9 o'clock has passed and is not run late.
    clock.at = datetime(2026, 12, 1, 10, 0, tzinfo=IST)
    assert await _scan(worker) == 1
    assert await _runs(client, owner.headers, workflow) == []
    clock.at = datetime(2026, 12, 1, 23, 0, tzinfo=IST)
    assert await _scan(worker) == 0  # Not due before tomorrow's slot.

    clock.at = datetime(2026, 12, 2, 9, 1, tzinfo=IST)
    assert await _scan(worker) == 1
    [run] = await _runs(client, owner.headers, workflow)
    assert run["event"]["slot"] == "2026-12-02T03:30:00+00:00"
    assert await _drain(worker) == 1
    done = (await _runs(client, owner.headers, workflow))[0]
    assert done["status"] == "completed" and done["subject"] == "Scheduled summary"
    assert await _messages(client, owner, space) == [
        "Open deals: 1 worth ₹1,00,000; closing this week: 0"
    ]
    clock.at = datetime(2026, 12, 2, 9, 30, tzinfo=IST)
    assert await _scan(worker) == 0
    assert len(await _runs(client, owner.headers, workflow)) == 1

    # The test run, and Run now, use the figures as they are now.
    tested = await client.post(
        f"/v1/business/automations/{workflow}/test", headers=owner.headers, json={}
    )
    assert tested.json()["steps"][0]["detail"].startswith(
        "Would post in #sales-floor: “Open deals: 1"
    )
    ran = await client.post(f"/v1/business/automations/{workflow}/run", headers=owner.headers)
    assert ran.status_code == 202 and ran.json()["event"]["summary"] is True


async def test_a_weekly_schedule_runs_for_each_matching_deal(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    clock: Clock,
) -> None:
    owner = await signup(client, mailbox)
    soon = await _deal(client, owner.headers, "week-1", expectedCloseAt="2026-12-03")
    await _deal(client, owner.headers, "week-2", expectedCloseAt="2026-12-10")
    won = await _deal(client, owner.headers, "week-3", expectedCloseAt="2026-12-02")
    await _move(client, owner.headers, won, "won")
    workflow = await _flow(
        client,
        owner.headers,
        "Closing this week",
        {
            "type": "schedule_deals",
            "frequency": "weekly",
            "weekday": 0,
            "at": "09:00",
            "match": "closing_this_week",
        },
        [_step("tell", "notify_person", {"to": "owner", "title": "{{deal.name}} closes soon"})],
    )
    clock.at = datetime(2026, 11, 30, 8, 0, tzinfo=IST)  # A Monday, before 9.
    assert await _scan(worker) == 1
    clock.at = datetime(2026, 11, 30, 9, 5, tzinfo=IST)
    assert await _scan(worker) == 1
    runs = await _runs(client, owner.headers, workflow)
    assert [r["recordRef"]["deal_id"] for r in runs] == [int(soon)]
    assert runs[0]["event"]["trigger"] == "schedule_deals"


def test_schedule_slots_in_the_company_time_zone() -> None:
    at = datetime(2027, 2, 27, 12, 0, tzinfo=IST)
    monthly = {"frequency": "monthly", "monthDay": 31, "at": "18:00"}
    # The 31st is the last day of a short month.
    assert automation_scan.next_slot(monthly, IST, at) == datetime(2027, 2, 28, 18, 0, tzinfo=IST)
    assert automation_scan.latest_slot(monthly, IST, at) == datetime(2027, 1, 31, 18, 0, tzinfo=IST)
    weekly = {"frequency": "weekly", "weekday": 4, "at": "09:30"}  # Friday.
    assert automation_scan.latest_slot(weekly, IST, at) == datetime(2027, 2, 26, 9, 30, tzinfo=IST)
    assert automation_scan.describe(weekly) == "every Friday at 9:30 AM"
    assert automation_scan.describe(monthly) == "on the 31st of every month at 6:00 PM"
    assert automation_scan.next_slot(weekly, IST, at).astimezone(UTC).date() == date(2027, 3, 5)


async def test_time_triggers_say_what_they_still_need(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    cases = [
        ({"type": "lead_quiet", "days": 0}, "from 1 to 90"),
        ({"type": "deal_quiet", "days": 91}, "from 1 to 90"),
        ({"type": "schedule", "frequency": "weekly", "at": "09:00"}, "day of the week"),
        ({"type": "schedule", "frequency": "daily", "at": "9am"}, "time it runs"),
        ({"type": "schedule_deals", "frequency": "daily", "at": "09:00"}, "which deals"),
    ]
    for index, (trigger, words) in enumerate(cases):
        made = await client.post(
            "/v1/business/automations",
            headers=owner.headers,
            json={"name": f"Case {index}", "trigger": trigger, "actions": [_tag("t")]},
        )
        assert made.status_code == 201, made.text
        assert any(words in p for p in made.json()["problems"]), (trigger, made.json()["problems"])
        # A quiet trigger with a tag step is otherwise fine: only the setting is missing.


async def test_a_lead_moving_stage_starts_its_workflow_from_any_screen(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    first = await _lead(client, owner, "stage-1")
    # No workflow starts from a lead's stage yet: nothing is written for one.
    await client.post(
        "/v1/leads/bulk-stage",
        headers=owner.headers,
        json={"leadIds": [first["id"]], "stage": "contacted"},
    )
    assert await _sql(admin_engine, "SELECT count(*) FROM automation_lead_changes") == [(0,)]

    workflow = await _flow(
        client,
        owner.headers,
        "Qualified leads",
        {"type": "lead_stage_changed", "fromStage": "contacted", "stage": "qualified"},
        [_tag("hot")],
    )
    second = await _lead(client, owner, "stage-2")
    for lead in (first, second):
        moved = await client.post(
            "/v1/leads/bulk-stage",
            headers=owner.headers,
            json={"leadIds": [lead["id"]], "stage": "qualified"},
        )
        assert moved.status_code == 200, moved.text
    assert await automation_scan.lead_changes_once(worker) is True
    assert await automation_scan.lead_changes_once(worker) is False
    # Only the lead that moved from Contacted.
    [run] = await _runs(client, owner.headers, workflow)
    assert run["recordRef"] == {"lead_id": int(first["id"])}
    assert (run["event"]["from_stage"], run["event"]["to_stage"]) == ("contacted", "qualified")
    assert await _drain(worker) == 1
    assert (await _runs(client, owner.headers, workflow))[0]["status"] == "completed"


async def test_people_without_automations_cannot_see_a_webhook_secret(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    workflow = await _flow(
        client,
        owner.headers,
        "Hook",
        {"type": "lead_created"},
        [_step("hook", "call_webhook", {"url": "https://hooks.example.com/x"})],
        publish=False,
    )
    url = f"/v1/business/automations/{workflow}/webhook-secret"
    assert (await client.get(url, headers=rep)).status_code == 403
    first = (await client.get(url, headers=owner.headers)).json()["secret"]
    second = (await client.get(url + "?generation=2", headers=owner.headers)).json()["secret"]
    assert first.startswith("whsec_") and first != second
    other = await signup(client, mailbox, "other@example.com")
    assert (await client.get(url, headers=other.headers)).status_code == 404
