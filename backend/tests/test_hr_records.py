from datetime import UTC, datetime, timedelta

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

TODAY = datetime.now(UTC).date().isoformat()
LAST_WEEK = (datetime.now(UTC).date() - timedelta(days=7)).isoformat()


def _employee(key: str, name: str, email: str, manager: str | None, salary: int) -> dict:
    return {
        "id": key,
        "name": name,
        "email": email,
        "title": "Staff",
        "department": "Sales",
        "managerId": manager,
        "status": "active",
        "salaryMonthly": salary,
        "salaryHistory": [{"from": "2026-01-01", "salaryMonthly": salary - 1000}],
    }


def _leave(key: str, employee: str, manager: str, status: str = "pending") -> dict:
    return {
        "id": key,
        "employeeId": employee,
        "employeeName": "Someone",
        "managerId": manager,
        "type": "casual",
        "from": "2026-11-10",
        "to": "2026-11-11",
        "days": 2,
        "reason": "Family visit",
        "status": status,
        "step": "manager",
        "route": [{"kind": "person", "id": manager, "name": "Ravi", "label": "Manager"}],
        "level": 0,
    }


async def _company(client: httpx.AsyncClient, mailbox: Mailbox):
    owner = await signup(client, mailbox)
    ravi = await accept_new(
        client, await invite(client, mailbox, owner, "ravi@example.com", role="manager")
    )
    asha = await accept_new(client, await invite(client, mailbox, owner, "asha@example.com"))
    meera = await accept_new(client, await invite(client, mailbox, owner, "meera@example.com"))
    seeded = await client.post(
        "/v1/hr/records/seed",
        headers=owner.headers,
        json={
            "records": {
                "employee": [
                    _employee("emp-001", "Owner", "owner@example.com", None, 200000),
                    _employee("emp-002", "Ravi", "RAVI@example.com", "emp-001", 90000),
                    _employee("emp-003", "Asha", "asha@example.com", "emp-002", 50000),
                    _employee("emp-004", "Meera", "meera@example.com", "emp-001", 60000),
                ],
                "leave": [_leave("leave-meera", "emp-004", "emp-001")],
            }
        },
    )
    assert seeded.status_code == 200, seeded.text
    return owner, ravi, asha, meera


async def _save(client, headers, kind, key, data, version=0):
    return await client.put(
        f"/v1/hr/records/{kind}/{key}",
        headers=headers,
        json={"data": data, "expected_version": version},
    )


async def test_everyone_sees_the_directory_but_only_their_own_pay(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, asha, _ = await _company(client, mailbox)
    mine = (await client.get("/v1/hr/records", headers=asha)).json()
    assert mine["me"] == "emp-003" and mine["admin"] is False
    pay = {item["key"]: item["data"]["salaryMonthly"] for item in mine["records"]["employee"]}
    assert pay == {"emp-001": 0, "emp-002": 0, "emp-003": 50000, "emp-004": 0}
    assert all(
        "salaryHistory" not in item["data"]
        for item in mine["records"]["employee"]
        if item["key"] != "emp-003"
    )
    assert mine["records"]["leave"] == []

    full = (await client.get("/v1/hr/records", headers=owner.headers)).json()
    assert full["admin"] is True and full["seeded"] is True
    assert {item["key"]: item["data"]["salaryMonthly"] for item in full["records"]["employee"]}[
        "emp-004"
    ] == 60000
    assert [item["key"] for item in full["records"]["leave"]] == ["leave-meera"]


async def test_leave_is_asked_for_yourself_and_decided_by_your_approver(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, meera = await _company(client, mailbox)
    for_someone = await _save(
        client, asha, "leave", "leave-x", _leave("leave-x", "emp-004", "emp-002")
    )
    assert for_someone.status_code == 403
    pre_approved = await _save(
        client, asha, "leave", "leave-y", _leave("leave-y", "emp-003", "emp-002", "approved")
    )
    assert pre_approved.status_code == 422

    asked = await _save(client, asha, "leave", "leave-a", _leave("leave-a", "emp-003", "emp-002"))
    assert asked.status_code == 200, asked.text
    assert asked.json()["version"] == 1

    # Meera is not Asha's approver, so she neither sees nor decides it.
    theirs = (await client.get("/v1/hr/records", headers=meera)).json()["records"]["leave"]
    assert [item["key"] for item in theirs] == ["leave-meera"]
    sneaky = {**asked.json()["data"], "status": "approved"}
    assert (await _save(client, meera, "leave", "leave-a", sneaky, 1)).status_code == 403

    # Ravi, her manager, sees and approves it, but cannot change what she asked for.
    seen = (await client.get("/v1/hr/records", headers=ravi)).json()["records"]["leave"]
    assert [item["key"] for item in seen] == ["leave-a"]
    decision = {**asked.json()["data"], "status": "approved", "step": "complete", "days": 9}
    approved = await _save(client, ravi, "leave", "leave-a", decision, 1)
    assert approved.status_code == 200, approved.text
    assert approved.json()["data"]["status"] == "approved"
    assert approved.json()["data"]["days"] == 2

    # While pending, she can withdraw her own request.
    second = await _save(client, asha, "leave", "leave-b", _leave("leave-b", "emp-003", "emp-002"))
    withdrawn = {**second.json()["data"], "status": "rejected"}
    assert (await _save(client, asha, "leave", "leave-b", withdrawn, 1)).status_code == 200

    # Once decided, Asha cannot quietly change it back.
    undo = {**approved.json()["data"], "status": "pending"}
    assert (await _save(client, asha, "leave", "leave-a", undo, 2)).status_code == 409

    # A save from an old copy is refused, not written over the newer one.
    stale = await _save(client, owner.headers, "leave", "leave-a", decision, 1)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"


async def test_only_hr_changes_employees_and_attendance_is_for_today(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, _ = await _company(client, mailbox)
    raise_pay = _employee("emp-003", "Asha", "asha@example.com", "emp-002", 999999)
    assert (await _save(client, asha, "employee", "emp-003", raise_pay, 1)).status_code == 403
    assert (
        await client.delete("/v1/hr/records/leave/leave-meera", headers=asha)
    ).status_code == 403

    today = {"id": "att-1", "employeeId": "emp-003", "date": TODAY, "status": "present"}
    assert (await _save(client, asha, "attendance", "att-1", today)).status_code == 200
    past = {"id": "att-2", "employeeId": "emp-003", "date": LAST_WEEK, "status": "present"}
    assert (await _save(client, asha, "attendance", "att-2", past)).status_code == 403
    someone = {"id": "att-3", "employeeId": "emp-004", "date": TODAY, "status": "present"}
    assert (await _save(client, asha, "attendance", "att-3", someone)).status_code == 403
    # Her manager can correct a past day for her.
    fixed = await _save(client, ravi, "attendance", "att-2", past)
    assert fixed.status_code == 200, fixed.text

    edited = await _save(
        client,
        owner.headers,
        "employee",
        "emp-003",
        _employee("emp-003", "Asha K", "asha@example.com", "emp-002", 55000),
        1,
    )
    assert edited.status_code == 200 and edited.json()["data"]["salaryMonthly"] == 55000


async def test_the_first_upload_adds_missing_kinds_only_and_only_by_hr(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, asha, _ = await _company(client, mailbox)
    again = await client.post(
        "/v1/hr/records/seed",
        headers=owner.headers,
        json={
            "records": {
                "employee": [_employee("emp-001", "Replaced", "x@example.com", None, 1)],
                "candidate": [{"id": "cand-1", "name": "From the browser"}],
            }
        },
    )
    assert again.status_code == 200
    records = again.json()["records"]
    # Employees were already there and stay as they were; candidates were not, and are added.
    assert {item["key"]: item["data"]["name"] for item in records["employee"]}["emp-001"] == "Owner"
    assert [item["data"]["name"] for item in records["candidate"]] == ["From the browser"]
    first = {"id": "org.roles", "value": ["server"]}
    assert (await _save(client, owner.headers, "config", "org.roles", first)).status_code == 200
    settings = await client.post(
        "/v1/hr/records/seed",
        headers=owner.headers,
        json={
            "records": {
                "config": [
                    {"id": "org.roles", "value": ["browser"]},
                    {"id": "org.departments", "value": ["Sales"]},
                ]
            }
        },
    )
    kept = {item["key"]: item["data"]["value"] for item in settings.json()["records"]["config"]}
    assert kept == {"org.roles": ["server"], "org.departments": ["Sales"]}
    refused = await client.post("/v1/hr/records/seed", headers=asha, json={"records": {}})
    assert refused.status_code == 403


async def test_the_server_writes_the_hr_log_and_nobody_changes_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, asha, _ = await _company(client, mailbox)
    entry = {
        "id": "audit-1",
        "action": "withdrawn",
        "recordId": "leave-x",
        # A made-up name and day are not kept.
        "actorId": "emp-001",
        "actorName": "Shalini Rao",
        "at": "2026-01-05T09:00:00Z",
    }
    assert (await _save(client, asha, "audit", "audit-1", entry)).status_code == 200
    assert (
        await _save(client, asha, "audit", "audit-1", {**entry, "action": "x"}, 1)
    ).status_code == 403
    assert (await client.get("/v1/hr/records", headers=asha)).json()["records"]["audit"] == []
    log = (await client.get("/v1/hr/records", headers=owner.headers)).json()["records"]["audit"]
    assert [item["key"] for item in log] == ["audit-1"]
    kept = log[0]["data"]
    me = (await client.get("/v1/hr/records", headers=asha)).json()["me"]
    assert kept["actorId"] == me != "emp-001" and kept["actorName"] != "Shalini Rao"
    assert not kept["at"].startswith("2026-01-05")

    # Words of their own are not a step, and a step on a colleague's record is not theirs to log.
    words = {"id": "audit-2", "action": "Shalini Rao approved it", "recordId": "leave-x"}
    assert (await _save(client, asha, "audit", "audit-2", words)).status_code == 422
    other = {"id": "audit-3", "action": "rejected", "recordId": "leave-meera"}
    assert (await _save(client, asha, "audit", "audit-3", other)).status_code == 403

    # Not even HR changes or deletes an entry.
    changed = await _save(client, owner.headers, "audit", "audit-1", {**entry, "action": "x1"}, 1)
    assert changed.status_code == 403
    gone = await client.delete("/v1/hr/records/audit/audit-1", headers=owner.headers)
    assert gone.status_code == 403


async def test_a_member_without_an_employee_record_cannot_ask_for_leave(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, _, _ = await _company(client, mailbox)
    newcomer = await accept_new(client, await invite(client, mailbox, owner, "new@example.com"))
    seen = (await client.get("/v1/hr/records", headers=newcomer)).json()
    assert seen["me"] is None and len(seen["records"]["employee"]) == 4
    asked = await _save(
        client, newcomer, "leave", "leave-n", _leave("leave-n", "emp-009", "emp-001")
    )
    assert asked.status_code == 403 and asked.json()["error"]["code"] == "no_employee_record"


async def test_hr_only_records_settings_and_payroll_months(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, _ = await _company(client, mailbox)
    candidate = {"id": "cand-1", "name": "New hire", "stage": "offer", "score": 80}
    assert (await _save(client, owner.headers, "candidate", "cand-1", candidate)).status_code == 200
    holidays = {
        "id": "operations.customHolidays",
        "value": [{"date": "2026-11-08", "name": "Diwali"}],
    }
    assert (
        await _save(client, owner.headers, "config", holidays["id"], holidays)
    ).status_code == 200
    # Payroll moves by its own steps, never by saving its record: not even HR may.
    run = {"id": "pay-2026-10", "month": "2026-10", "status": "locked"}
    refused = await _save(client, owner.headers, "payroll_run", "pay-2026-10", run)
    assert refused.status_code == 403
    for step in ("start", "submit", "approve", "lock"):
        moved = await client.post(f"/v1/hr/payroll/2026-10/{step}", headers=owner.headers, json={})
        assert moved.status_code == 200, moved.text

    for headers in (asha, ravi):
        seen = (await client.get("/v1/hr/records", headers=headers)).json()["records"]
        assert seen["candidate"] == []
        assert seen["config"][0]["data"]["value"][0]["name"] == "Diwali"
        month = seen["payroll_run"][0]["data"]
        assert month["status"] == "locked" and month["gross"] == 0 and month["net"] == 0
        assert "steps" not in month and "digest" not in month

    full = (await client.get("/v1/hr/records", headers=owner.headers)).json()["records"]
    assert full["candidate"][0]["data"]["name"] == "New hire"
    assert full["payroll_run"][0]["data"]["gross"] == 396000  # as paid until November

    for kind, key, data in (
        ("candidate", "cand-2", {"id": "cand-2", "name": "Sneaky"}),
        ("config", "org.roles", {"id": "org.roles", "value": []}),
        ("payroll_run", "pay-2026-11", {"id": "pay-2026-11", "status": "locked"}),
    ):
        refused = await _save(client, asha, kind, key, data)
        assert refused.status_code == 403, (kind, refused.text)


async def test_a_leave_decision_is_one_line_in_the_audit_log_naming_the_leave(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, _, _ = await _company(client, mailbox)
    rejected = {**_leave("leave-meera", "emp-004", "emp-001"), "status": "rejected"}
    decided = await _save(client, owner.headers, "leave", "leave-meera", rejected, 1)
    assert decided.status_code == 200, decided.text
    # The HR screen saves the decision with its entry in HR's own trail.
    step = {"id": "audit-r", "action": "rejected", "recordId": "leave-meera", "actorId": "emp-001"}
    assert (await _save(client, owner.headers, "audit", "audit-r", step)).status_code == 200

    log = (await client.get("/v1/audit/events?area=hr", headers=owner.headers)).json()["events"]
    assert [row["what"] for row in log if row["action"] != "hr.records_uploaded"] == [
        "Rejected the leave of Someone, 10–11 Nov"
    ]


async def test_a_page_open_on_another_company_changes_no_hr_records(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    me = (await client.get("/v1/me", headers=owner.headers)).json()
    opened = {"company": me["tenant"]["id"], "person": me["user"]["id"]}
    url = "/v1/hr/records"
    candidate = {"id": "cand-1", "name": "Of the first company"}
    # While the session is still in the page's company, it uploads as before.
    own = await client.post(
        f"{url}/seed",
        headers=owner.headers,
        params=opened,
        json={"records": {"candidate": [candidate]}},
    )
    assert own.status_code == 200, own.text
    second = await client.post(
        "/v1/portfolio/companies",
        headers=owner.headers,
        json={"name": "Pune Retail", "industry": "Retail"},
    )
    moved = await client.post(
        "/v1/me/switch-tenant", headers=owner.headers, json={"tenant_id": int(second.json()["id"])}
    )
    headers = {"Authorization": f"Bearer {moved.json()['access_token']}"}
    body = {"data": candidate, "expected_version": 0}
    late = {"headers": headers, "params": opened}
    answers = [
        await client.get(url, **late),
        await client.post(f"{url}/seed", **late, json={"records": {"candidate": [candidate]}}),
        await client.put(f"{url}/candidate/cand-1", **late, json=body),
        await client.delete(f"{url}/candidate/cand-1", **late),
    ]
    assert [(a.status_code, a.json()["error"]["code"]) for a in answers] == [
        (409, "session_moved")
    ] * 4
    here = (await client.get(url, headers=headers)).json()["records"]
    assert here.get("candidate", []) == []


async def test_joiners_and_late_joiner_tasks_show_on_the_overview_and_the_audit_names_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = (await _company(client, mailbox))[0]
    soon = (datetime.now(UTC).date() + timedelta(days=20)).isoformat()
    joiner = _employee("emp-009", "Kavya", "kavya@example.com", "emp-001", 40000)
    task = {"id": "onb-1", "employeeId": "emp-009", "title": "Laptop", "status": "open"}
    for kind, data in (
        ("employee", joiner | {"joiningDate": soon, "status": "onboarding"}),
        ("onboarding", task | {"dueAt": LAST_WEEK}),
    ):
        saved = await client.put(
            f"/v1/hr/records/{kind}/{data['id']}",
            headers=owner.headers,
            json={"data": data, "expected_version": 0},
        )
        assert saved.status_code == 200, saved.text
    company = (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()[
        "companies"
    ][0]
    assert company["people"]["joining"] == 1 and company["people"]["lateJoinerTasks"] == 1
    assert any("1 task for new joiners is past" in line["text"] for line in company["attention"])
    audit = (await client.get("/v1/audit/events", headers=owner.headers)).text
    assert "Changed the employee record of Kavya" in audit
    assert "Changed a joining task of Kavya" in audit
