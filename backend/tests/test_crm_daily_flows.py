"""Daily CRM flows from the CRM & Sales audit: a written follow-up counts as contact, a decided
deal or lost lead takes its reminders and next step with it, tasks Janus makes are due in working
hours (B5); the hidden manual source is not found (B7); a rep's pipeline is the same on every
screen (B14)."""

from datetime import UTC, datetime

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.crm import sequences_time as timing
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_public_api import _auth, _key


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], key: str, phone: str) -> dict:
    created = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": key},
        json={"name": f"Lead {key}", "phone": phone, "source": "manual"},
    )
    assert created.status_code == 201, created.text
    return dict(created.json())


async def _follow_up(client: httpx.AsyncClient, headers: dict[str, str], lead_id: str) -> None:
    wrote = await client.post(
        f"/v1/leads/{lead_id}/notes",
        headers=headers,
        json={"body": "Spoke to him, call back next week", "nextFollowUpOn": "2026-12-15"},
    )
    assert wrote.status_code in (200, 201), wrote.text


async def _open_follow_ups(admin_engine: AsyncEngine, lead_id: str) -> int:
    async with admin_engine.begin() as db:
        return int(
            await db.scalar(
                text(
                    "SELECT count(*) FROM crm_activities WHERE lead_id = :id"
                    " AND completed_at IS NULL AND deleted_at IS NULL"
                ),
                {"id": int(lead_id)},
            )
            or 0
        )


async def test_a_written_follow_up_counts_as_contact(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "touch-1", "9000000501")
    await _follow_up(client, owner.headers, lead["id"])
    async with admin_engine.begin() as db:
        row = (
            await db.execute(
                text("SELECT stage, first_touched_at, first_touch_kind FROM leads WHERE id = :id"),
                {"id": int(lead["id"])},
            )
        ).one()
    assert row[0] == "contacted" and row[1] is not None and row[2] == "follow_up"


async def test_winning_a_deal_withdraws_its_reminders_and_next_step(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "won-2", "9000000502")
    deal = (
        await client.post(
            f"/v1/leads/{lead['id']}/deal",
            headers=owner.headers,
            json={"name": "Order", "amount": "50000", "stage": "qualified"},
        )
    ).json()
    await _follow_up(client, owner.headers, lead["id"])
    assert await _open_follow_ups(admin_engine, lead["id"]) == 1
    body = {"name": "Order", "amount": "50000", "stage": "qualified", "version": deal["version"]}
    step = await client.put(
        f"/v1/deals/{deal['id']}", headers=owner.headers, json={**body, "nextStep": "Send sample"}
    )
    assert step.status_code == 200, step.text
    won = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=owner.headers,
        json={**body, "stage": "won", "version": step.json()["version"]},
    )
    assert won.status_code == 200, won.text
    assert won.json()["nextStep"] is None
    assert await _open_follow_ups(admin_engine, lead["id"]) == 0
    got = (await client.get(f"/v1/leads/{lead['id']}", headers=owner.headers)).json()
    assert got.get("nextFollowUpOn") is None
    # Nobody is told about their own win; the history names the follow-up it closed.
    bell = (await client.get("/v1/notifications", headers=owner.headers)).json()["items"]
    assert [e for e in bell if e["kind"] == "tasks_withdrawn"] == []
    journey = (
        await client.get(f"/v1/contacts/{lead['customerId']}/journey", headers=owner.headers)
    ).json()
    closed = [e for e in journey if e["action"] == "activity.withdrawn"]
    assert [(e["title"], e["detail"]) for e in closed] == [
        ("Follow-ups closed", "Follow up with Lead won-2 (Deal won)")
    ]


async def test_a_withdrawn_follow_up_is_on_the_deal_history_and_can_be_reopened(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, rep, "won-3", "9000000508")
    deal = (
        await client.post(
            f"/v1/leads/{lead['id']}/deal", headers=rep, json={"name": "Order", "amount": "9000"}
        )
    ).json()
    await _follow_up(client, rep, lead["id"])
    won = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=owner.headers,
        json={"name": "Order", "amount": "9000", "stage": "won", "version": deal["version"]},
    )
    assert won.status_code == 200, won.text
    # The rep wrote the follow-up and the Owner won the deal: the rep is told it was closed.
    bell = (await client.get("/v1/notifications", headers=rep)).json()["items"]
    assert [(e["kind"], e["title"]) for e in bell if e["kind"] == "tasks_withdrawn"] == [
        ("tasks_withdrawn", "1 follow-up closed: Deal won.")
    ]
    history = (await client.get(f"/v1/deals/{deal['id']}/events", headers=rep)).json()
    closed = [e for e in history if e["action"] == "activity.withdrawn"]
    assert len(closed) == 1 and closed[0]["details"]["why"] == "Deal won."
    # The rep finds it among the withdrawn, not on the open list, and puts it back.
    gone = (await client.get("/v1/activities?bucket=withdrawn", headers=rep)).json()
    assert [(a["id"], a["outcomeNote"]) for a in gone] == [
        (closed[0]["details"]["ids"], "Deal won.")
    ]
    task = gone[0]["id"]
    assert (await client.get("/v1/activities?bucket=open", headers=rep)).json() == []
    other = await accept_new(client, await invite(client, mailbox, owner, "rep2@example.com"))
    assert (await client.get("/v1/activities?bucket=withdrawn", headers=other)).json() == []
    assert (await client.post(f"/v1/activities/{task}/reopen", headers=other)).status_code == 403
    back = await client.post(f"/v1/activities/{task}/reopen", headers=rep)
    assert back.status_code == 200, back.text
    assert (back.json()["outcome"], back.json()["completedAt"]) == (None, None)
    assert await _open_follow_ups(admin_engine, lead["id"]) == 1
    assert (await client.get("/v1/activities?bucket=withdrawn", headers=rep)).json() == []
    # A task its owner deleted is not "withdrawn" and stays deleted, even one marked cancelled.
    cancelled = await client.patch(
        f"/v1/activities/{task}", headers=rep, json={"outcome": "cancelled"}
    )
    assert cancelled.status_code == 200, cancelled.text
    assert (await client.delete(f"/v1/activities/{task}", headers=rep)).status_code == 204
    assert (await client.get("/v1/activities?bucket=withdrawn", headers=rep)).json() == []
    assert (await client.post(f"/v1/activities/{task}/reopen", headers=rep)).status_code == 404


async def test_a_task_given_to_someone_else_tells_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    rep_id = (await client.get("/v1/me", headers=rep)).json()["user"]["id"]
    lead = await _lead(client, owner.headers, "given-1", "9000000509")
    task = {
        "kind": "call",
        "subject": "Call about the sample",
        "leadId": lead["id"],
        "contactId": lead["customerId"],
        "dueAt": "2026-12-10T05:30:00Z",
    }
    mine = await client.post("/v1/activities", headers=owner.headers, json=task)
    assert mine.status_code == 201, mine.text
    given = await client.post(
        "/v1/activities", headers=owner.headers, json={**task, "assignedTo": rep_id}
    )
    assert given.status_code == 201, given.text

    def told(rows: list[dict]) -> list[tuple[str, str, str]]:
        return [(e["title"], e["body"], e["link"]) for e in rows if e["kind"] == "task_assigned"]

    bell = (await client.get("/v1/notifications", headers=rep)).json()["items"]
    assert told(bell) == [
        (
            "Owner gave you a task: Call about the sample",
            "Lead given-1 · due 10 Dec, 11:00 AM",
            f"/activities?open={given.json()['id']}&workspace=crm-sales",
        )
    ]
    # Handing one over tells the new person; your own tasks never tell you.
    moved = await client.patch(
        f"/v1/activities/{mine.json()['id']}", headers=owner.headers, json={"assignedTo": rep_id}
    )
    assert moved.status_code == 200, moved.text
    bell = (await client.get("/v1/notifications", headers=rep)).json()["items"]
    assert len(told(bell)) == 2
    me = (await client.get("/v1/notifications", headers=owner.headers)).json()["items"]
    assert told(me) == []


async def test_losing_a_lead_withdraws_its_reminders(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "lost-1", "9000000503")
    await _follow_up(client, owner.headers, lead["id"])
    lost = await client.post(
        "/v1/leads/bulk-stage",
        headers=owner.headers,
        json={"leadIds": [lead["id"]], "stage": "lost", "lostCategory": "price"},
    )
    assert lost.status_code == 200, lost.text
    assert await _open_follow_ups(admin_engine, lead["id"]) == 0


def test_tasks_made_at_night_are_due_the_next_working_morning() -> None:
    settings = timing.defaults("Asia/Kolkata", {})
    # Saturday 23:00 IST (17:30 UTC) + 4 hours is Sunday night: due Monday at 09:30.
    due = timing.next_window(datetime(2026, 12, 5, 21, 30, tzinfo=UTC), settings)
    local = due.astimezone(timing.zone(settings))
    assert (local.weekday(), local.hour, local.minute) == (0, 9, 30)


async def test_the_hidden_manual_source_is_not_found_not_a_crash(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await _lead(client, owner.headers, "manual-1", "9000000504")
    async with admin_engine.begin() as db:
        manual = await db.scalar(text("SELECT id FROM source_connections WHERE kind = 'manual'"))
    assert manual is not None
    assert (await client.get(f"/v1/sources/{manual}", headers=owner.headers)).status_code == 404


async def test_a_reps_pipeline_leaves_out_the_unassigned_pool(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    mine = await _lead(client, rep, "pipe-1", "9000000505")
    made = await client.post(
        f"/v1/leads/{mine['id']}/deal", headers=rep, json={"name": "Mine", "amount": "7000"}
    )
    assert made.status_code == 200, made.text
    pooled = await _lead(client, owner.headers, "pipe-2", "9000000506")
    made = await client.post(
        f"/v1/leads/{pooled['id']}/deal",
        headers=owner.headers,
        json={"name": "Pool", "amount": "100000"},
    )
    assert made.status_code == 200, made.text
    freed = await client.post(
        "/v1/leads/assign", headers=owner.headers, json={"leadIds": [pooled["id"]], "ownerId": None}
    )
    assert freed.status_code == 200, freed.text
    customers = (await client.get("/v1/customers/summary", headers=rep)).json()
    overview = (await client.get("/v1/crm/analytics/summary", headers=rep)).json()["now"]
    assert customers["openDealValue"] == overview["openValue"]
    assert customers["openDealValue"] == "7000.00"
    # The card says what it leaves out, and the pooled customer it lists opens for the rep.
    assert (customers["unassignedDeals"], customers["unassignedDealValue"]) == (1, "100000.00")
    pooled_customer = f"/v1/contacts/{pooled['customerId']}"
    for path in (pooled_customer, f"{pooled_customer}/account", f"{pooled_customer}/calls"):
        assert (await client.get(path, headers=rep)).status_code == 200, path
    other = await accept_new(client, await invite(client, mailbox, owner, "rep2@example.com"))
    theirs = await _lead(client, other, "pipe-3", "9000000507")
    assert (
        await client.get(f"/v1/contacts/{theirs['customerId']}", headers=rep)
    ).status_code == 404
    # The owner, who hands leads out, sees both.
    stats = (await client.get("/v1/crm/analytics/summary", headers=owner.headers)).json()["now"]
    assert stats["openValue"] == "107000.00"


async def test_forecast_shows_commit_slipped_and_undated_and_agrees_on_target(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    from datetime import date as day

    owner = await signup(client, mailbox)
    this_month = day.today().strftime("%Y-%m")
    deals = {}
    for key, phone in (
        ("commit", "9000000801"),
        ("slipped", "9000000802"),
        ("undated", "9000000803"),
    ):
        lead = await _lead(client, owner.headers, f"fc-{key}", phone)
        made = await client.post(
            f"/v1/leads/{lead['id']}/deal",
            headers=owner.headers,
            json={"name": f"Deal {key}", "amount": "10000", "stage": "negotiation"},
        )
        assert made.status_code == 200, made.text
        deals[key] = made.json()["id"]
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE deals SET expected_close_at = CURRENT_DATE WHERE id = :id"),
            {"id": int(deals["commit"])},
        )
        await db.execute(
            text("UPDATE deals SET expected_close_at = CURRENT_DATE - 60 WHERE id = :id"),
            {"id": int(deals["slipped"])},
        )
        await db.execute(
            text("UPDATE deals SET expected_close_at = NULL WHERE id = :id"),
            {"id": int(deals["undated"])},
        )
    f = (await client.get(f"/v1/forecast?period={this_month}", headers=owner.headers)).json()
    # Negotiation is a Commit stage by default.
    assert f["commit"] == "10000.00" and f["bestCase"] == "10000.00"
    assert f["slipped"]["count"] == 1 and f["slipped"]["deals"][0]["name"] == "Deal slipped"
    assert f["undated"]["count"] == 1 and f["undated"]["value"] == "10000.00"

    goal = await client.post(
        "/v1/targets",
        headers=owner.headers,
        json={"period": this_month, "targetAmount": "50000", "ownerId": None},
    )
    assert goal.status_code in (200, 201), goal.text
    f = (await client.get(f"/v1/forecast?period={this_month}", headers=owner.headers)).json()
    t = (await client.get("/v1/crm/analytics/target", headers=owner.headers)).json()
    assert f["targetAmount"] == "50000.00" and t["target"] == "50000.00"


async def test_attainment_is_none_without_a_target_and_people_with_one_come_first(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    me = (await client.get("/v1/me", headers=owner.headers)).json()["user"]["id"]
    # The company's month, not this machine's.
    meta = (await client.get("/v1/crm/analytics/meta", headers=owner.headers)).json()
    month = meta["today"][:7]
    lead = await _lead(client, owner.headers, "att-1", "9000000901")
    won = await client.post(
        f"/v1/leads/{lead['id']}/deal",
        headers=owner.headers,
        json={"name": "Won order", "amount": "376000", "stage": "won"},
    )
    assert won.status_code == 200, won.text

    reps = (await client.get(f"/v1/forecast/reps?period={month}", headers=owner.headers)).json()
    assert [(r["ownerId"], r["attainmentPct"]) for r in reps] == [(str(me), None)]

    goal = await client.post(
        "/v1/targets",
        headers=owner.headers,
        json={"period": month, "targetAmount": "500000", "ownerId": str(me)},
    )
    assert goal.status_code in (200, 201), goal.text
    reps = (await client.get(f"/v1/forecast/reps?period={month}", headers=owner.headers)).json()
    assert [(r["ownerId"], r["attainmentPct"]) for r in reps] == [(str(me), "75.2")]


async def test_a_deal_history_says_each_change_once_with_readable_dates(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "once-1", "9000000911")
    await _follow_up(client, owner.headers, lead["id"])
    deal = (
        await client.post(
            f"/v1/leads/{lead['id']}/deal",
            headers=owner.headers,
            json={"name": "Order", "amount": "240000", "stage": "new"},
        )
    ).json()
    version = deal["version"]
    for stage in ("proposal", "won"):
        moved = await client.put(
            f"/v1/deals/{deal['id']}",
            headers=owner.headers,
            # As the deal form sends it: the forecast category follows the stage.
            json={
                "name": "Order",
                "amount": "240000",
                "stage": stage,
                "forecastCategory": "auto",
                "version": version,
            },
        )
        assert moved.status_code == 200, moved.text
        version = moved.json()["version"]

    journey = (
        await client.get(f"/v1/contacts/{lead['customerId']}/journey", headers=owner.headers)
    ).json()
    said = [
        (e["title"], e["detail"]) for e in journey if e["action"].startswith(("deal.", "lead.f"))
    ]
    assert said == [
        ("Follow-up logged", "Next follow-up: 15 Dec 2026"),
        ("Converted to deal", "Order · new"),
        ("Deal stage changed", "New → Proposal"),
        ("Deal won", "Amount: ₹2,40,000"),
    ]
    history = (await client.get(f"/v1/deals/{deal['id']}/events", headers=owner.headers)).json()
    # Every row of each change, in order, for the page to say once; a forecast category that
    # follows the stage is no change of details of its own.
    assert [e["action"] for e in history] == [
        "deal.won",
        "deal.stage_changed",
        "deal.updated",
        "activity.withdrawn",
        "deal.stage_changed",
        "deal.updated",
        "deal.created",
    ]


async def test_workspaces_refuse_a_taken_name_and_count_what_each_person_sees(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    assert made.status_code == 201, made.text
    again = await client.post(
        "/v1/crm-workspaces", headers=owner.headers, json={"name": "  exports "}
    )
    assert again.status_code == 409 and again.json()["error"]["code"] == "name_taken"
    await _lead(client, rep, "ws-mine", "9000000901")
    await _lead(client, owner.headers, "ws-owner", "9000000902")
    default = lambda rows: next(w for w in rows if w["isDefault"])  # noqa: E731
    mine = default((await client.get("/v1/crm-workspaces", headers=rep)).json())
    everyone = default((await client.get("/v1/crm-workspaces", headers=owner.headers)).json())
    assert mine["leadCount"] == 1 and everyone["leadCount"] == 2


def test_the_assistant_understands_every_question_it_suggests() -> None:
    from janus_api.crm import assistant

    starters = [
        "Which deals are stuck?",
        "Aaj kaun se follow-up due hain?",
        "Who are my top leads?",
        "Which new leads has nobody contacted?",
        "How much have we won this month?",
        "Why are we losing deals?",
    ]
    for question in [*assistant.CAN_ANSWER, *starters]:
        assert assistant.intent_of(question) is not None, question
    assert assistant.intent_of("Which new leads have nobody contacted?") == "not_contacted"
    assert assistant.intent_of("kis lead ko kisi ne call nahi kiya") == "not_contacted"


def test_the_assistant_tells_requests_for_work_from_questions() -> None:
    from janus_api.crm import action_rules, assistant

    # Every suggested question stays a question; requests for work are proposals first.
    starters = [*assistant.CAN_ANSWER, "Aaj kaun se follow-up due hain?", "aaj ke follow-ups"]
    for question in starters:
        assert action_rules.kind_of(question) is None, question
    asks = {
        "add a follow-up task tomorrow 11am": "create_task",
        "Add a call task for my newest lead tomorrow 11am": "create_task",
        "kal 11 baje Sharma ko call karna hai": "create_task",
        "Log a call with my newest lead: interested, send quote": "log_activity",
        "Ramesh se baat hui: interested hai": "log_activity",
        "Move my biggest open deal to Negotiation": "move_stage",
        "Gupta deal ko negotiation mein daal do": "move_stage",
        "naya lead daalo: Ramesh 9811122334": "create_lead",
        "Sharma wala lead Priya ko de do": "assign_lead",
        "Set the next follow-up for Ramesh on Friday": "update_lead",
        "Send a WhatsApp to Sharma": "cant",
    }
    for question, kind in asks.items():
        assert action_rules.kind_of(question) == kind, question


async def test_notifications_tell_a_rep_what_needs_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    await _lead(client, rep, "nt-1", "9000003001")
    await _lead(client, owner.headers, "nt-2", "9000003002")
    got = await client.get("/v1/crm/analytics/needs-you", headers=rep)
    assert got.status_code == 200, got.text
    needs = {n["kind"]: n for n in got.json()}
    # The rep's own new lead, not the owner's.
    assert needs["not_contacted"]["count"] == 1
    assert needs["not_contacted"]["text"] == "1 new lead nobody has called"
    assert needs["not_contacted"]["ask"] == "Which new leads have nobody contacted?"


async def test_a_returning_customers_enquiry_from_the_api_becomes_a_lead(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    key = _auth(await _key(client, owner, ["leads:write", "leads:read"], "Website"))
    body = {"name": "Ravi Kumar", "phone": "9811100001", "company": "Kumar Silks"}
    first = await client.post("/public/v1/leads", headers=key, json=body)
    assert first.status_code == 201, first.text
    # An open lead still stops a second one, as the API docs say.
    again = await client.post("/public/v1/leads", headers=key, json=body)
    assert again.status_code == 409, again.text
    assert again.json()["error"]["code"] == "duplicate_contact_leads"
    lost = await client.patch(
        f"/v1/leads/{first.json()['id']}",
        headers=owner.headers,
        json={"stage": "lost", "lostReason": "Budget"},
    )
    assert lost.status_code == 200, lost.text
    # A person typing it in Janus is still warned first that this is a customer (T-crm-sales-86).
    typed = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "typed-1"},
        json={"name": "Ravi Kumar", "phone": "9811100001"},
    )
    assert typed.status_code == 409, typed.text
    assert "already a customer" in typed.json()["error"]["message"]
    # An integration has nobody to press "Add anyway": the repeat enquiry is a new lead on the
    # same customer, and a name it spells differently does not rename them.
    back = await client.post(
        "/public/v1/leads",
        headers=key,
        json={"name": "R Kumar", "phone": "9811100001", "company": "RK", "requirement": "Silk"},
    )
    assert back.status_code == 201, back.text
    assert back.json()["customerId"] == first.json()["customerId"]
    customer = (
        await client.get(f"/v1/contacts/{first.json()['customerId']}", headers=owner.headers)
    ).json()
    assert (customer["name"], customer["company"]) == ("Ravi Kumar", "Kumar Silks")


async def test_a_note_withdraws_the_planned_call_with_its_own_reason(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "note-1", "9000000702")
    task = await client.post(
        "/v1/activities",
        headers={**owner.headers, "Idempotency-Key": "t-note-1"},
        json={
            "kind": "call",
            "subject": "Call Mr Rao",
            "leadId": lead["id"],
            "contactId": lead["customerId"],
            "dueAt": "2026-12-30T05:00:00Z",
        },
    )
    assert task.status_code == 201, task.text
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE crm_activities SET source = 'automation' WHERE id = :id"),
            {"id": int(task.json()["id"])},
        )
    wrote = await client.post(
        f"/v1/leads/{lead['id']}/notes",
        headers=owner.headers,
        json={"body": "Spoke to Mr Rao, budget is 4L"},
    )
    assert wrote.status_code in (200, 201), wrote.text
    # The note's words stay on the note: the history and the task carry a fixed reason.
    async with admin_engine.begin() as db:
        why = (
            await db.execute(
                text(
                    "SELECT details->>'why' FROM audit_log WHERE action = 'activity.withdrawn'"
                    " UNION ALL SELECT outcome_note FROM crm_activities WHERE id = :id"
                ),
                {"id": int(task.json()["id"])},
            )
        ).all()
    assert [row[0] for row in why] == ["Followed up by note.", "Followed up by note."]
    journey = (
        await client.get(f"/v1/contacts/{lead['customerId']}/journey", headers=owner.headers)
    ).json()
    closed = [(e["title"], e["detail"]) for e in journey if e["action"] == "activity.withdrawn"]
    assert closed == [("Follow-ups closed", "Call Mr Rao (Followed up by note)")]
