"""The month's payroll in HR, step by step, and the payslips and money that come out of it."""

from datetime import date, timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from janus_api.hr.models import HrRecord
from janus_api.hr.payroll import esi
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite
from tests.test_hr_records import _company, _employee, _save

LAST = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)
MONTH = f"{LAST:%Y-%m}"


def test_a_short_month_does_not_bring_a_higher_salary_under_esi() -> None:
    assert esi(18_065, 40_000) == 0
    assert esi(10_000, 20_000) == 75


async def _step(client: httpx.AsyncClient, headers, step: str, reason: str = "", month=MONTH):
    return await client.post(
        f"/v1/hr/payroll/{month}/{step}", headers=headers, json={"reason": reason}
    )


async def _records(client: httpx.AsyncClient, headers, kind: str) -> dict[str, dict]:
    rows = (await client.get("/v1/hr/records", headers=headers)).json()["records"][kind]
    return {row["key"]: row["data"] for row in rows}


def _line(month: dict, key: str) -> dict:
    return next(line for line in month["lines"] if line["employeeId"] == key)


async def test_unpaid_days_claims_and_loans_reach_the_payslip_once_it_is_locked(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, _ = await _company(client, mailbox)
    before = (await client.get(f"/v1/hr/payroll/{MONTH}", headers=owner.headers)).json()
    assert before["status"] == "none"
    full = _line(before, "emp-003")
    assert full["unpaidDays"] == 0 and full["paidDays"] == full["totalDays"]

    records = {
        # Two working days of leave without pay.
        "leave": [
            {
                "id": "leave-unpaid",
                "employeeId": "emp-003",
                "type": "unpaid",
                "from": f"{MONTH}-01",
                "to": f"{MONTH}-07",
                "days": 5,
                "status": "approved",
                "approverId": "emp-002",
            }
        ],
        "expense": [
            {
                "id": "exp-1",
                "employeeId": "emp-003",
                "amount": 1200,
                "submittedAt": f"{MONTH}-10",
                "status": "approved",
            }
        ],
        "loan": [
            {
                "id": "loan-1",
                "employeeId": "emp-003",
                "amount": 10000,
                "monthlyEmi": 4000,
                "totalRepaid": 7000,
                "approvedAt": "2026-01-10",
                "status": "repaying",
            }
        ],
    }
    for kind, rows in records.items():
        for row in rows:
            saved = await _save(client, owner.headers, kind, row["id"], row)
            assert saved.status_code == 200, saved.text

    month = (await _step(client, owner.headers, "start")).json()
    line = _line(month, "emp-003")
    assert line["unpaidDays"] == 5
    assert line["paidDays"] == line["totalDays"] - 5
    assert line["gross"] < full["gross"]
    # The claim is paid and only what is left of the loan is taken; neither changes the net pay.
    assert (line["claims"], line["loan"]) == (1200, 3000)
    assert line["payable"] == line["net"] + 1200 - 3000
    assert line["net"] == line["gross"] - line["pf"] - line["esi"] - line["pt"] - line["tds"]

    # No payslip for anyone until the month is locked.
    assert (await client.get("/v1/hr/payslips", headers=asha)).json() == []
    for step in ("submit", "approve", "lock"):
        moved = await _step(client, owner.headers, step)
        assert moved.status_code == 200, moved.text
    (mine,) = (await client.get("/v1/hr/payslips", headers=asha)).json()
    assert mine["month"] == MONTH and mine["payable"] == line["payable"]
    assert mine["pan"] is None and mine["bank"] is None
    assert (await _records(client, asha, "expense"))["exp-1"]["status"] == "paid"
    loan = (await _records(client, asha, "loan"))["loan-1"]
    assert loan["status"] == "closed" and loan["totalRepaid"] == 10000
    # A loan is the person's own business: their manager does not see it.
    assert await _records(client, ravi, "loan") == {}

    # The Portfolio shows the same month, and opening it again undoes all of it.
    company = f"/v1/portfolio/companies/{owner.tenant_id}/payroll"
    shown = (await client.get(f"{company}/{MONTH}", headers=owner.headers)).json()
    assert shown["kept"] is True
    assert float(shown["net"]) == sum(x["net"] for x in moved.json()["lines"])
    assert (await _step(client, owner.headers, "reopen")).status_code == 422
    opened = await _step(client, owner.headers, "reopen", "Wrong leave days")
    assert opened.status_code == 200 and opened.json()["status"] == "draft"
    assert (await client.get("/v1/hr/payslips", headers=asha)).json() == []
    assert (await _records(client, asha, "expense"))["exp-1"]["status"] == "approved"
    assert (await _records(client, asha, "loan"))["loan-1"]["totalRepaid"] == 7000


async def test_a_second_person_approves_and_changed_figures_are_approved_again(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, _ = await _company(client, mailbox)
    made = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "People desk", "permissions": ["hr:manage"]},
    )
    assert made.status_code == 201, made.text
    hr = await accept_new(
        client, await invite(client, mailbox, owner, "hr@example.com", role="People desk")
    )
    for headers in (ravi, asha):
        assert (await client.get(f"/v1/hr/payroll/{MONTH}", headers=headers)).status_code == 403
        assert (await _step(client, headers, "start")).status_code == 403
    now = f"{date.today():%Y-%m}"
    assert (await _step(client, hr, "start", month=now)).status_code == 422

    assert (await _step(client, hr, "start")).status_code == 200
    assert (await _step(client, hr, "lock")).status_code == 409
    assert (await _step(client, hr, "submit")).json()["mayApprove"] is False
    alone = await _step(client, hr, "approve")
    assert alone.status_code == 403 and alone.json()["error"]["code"] == "second_person"
    assert (await _step(client, owner.headers, "approve")).status_code == 200

    raised = _employee("emp-003", "Asha", "asha@example.com", "emp-002", 55000)
    version = next(
        row["version"]
        for row in (await client.get("/v1/hr/records", headers=hr)).json()["records"]["employee"]
        if row["key"] == "emp-003"
    )
    assert (await _save(client, hr, "employee", "emp-003", raised, version)).status_code == 200
    seen = (await client.get(f"/v1/hr/payroll/{MONTH}", headers=hr)).json()
    assert seen["changedSinceApproval"] is True
    refused = await _step(client, hr, "lock")
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "payroll_changed"
    # A month HR is working on is not run from the Portfolio behind its back.
    company = f"/v1/portfolio/companies/{owner.tenant_id}/payroll"
    taken = await client.post(company, headers=owner.headers, json={"month": MONTH})
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "payroll_open"

    assert (await _step(client, hr, "return", "Asha's raise")).json()["status"] == "draft"
    assert (await _step(client, hr, "submit")).status_code == 200
    assert (await _step(client, owner.headers, "approve")).status_code == 200
    assert (await _step(client, hr, "lock")).json()["status"] == "locked"
    assert (await _step(client, hr, "reopen", "Another look")).status_code == 403
    posted = await client.post(company, headers=owner.headers, json={"month": MONTH})
    assert posted.json() == {"posted": True}
    closed = await _step(client, owner.headers, "reopen", "Another look")
    assert closed.status_code == 409 and closed.json()["error"]["code"] == "payroll_posted"


async def test_a_month_run_from_the_portfolio_is_locked_in_hr_and_settlement_sees_it_paid(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, asha, _ = await _company(client, mailbox)
    last_day = f"{MONTH}-10"
    url = f"/v1/hr/settlement/emp-003?last_day={last_day}"
    assert (await client.get(url, headers=asha)).status_code == 403
    due = (await client.get(url, headers=owner.headers)).json()
    assert due["paidInPayroll"] is False and due["line"]["paidDays"] == 10
    await client.post(
        f"/v1/portfolio/companies/{owner.tenant_id}/payroll",
        headers=owner.headers,
        json={"month": MONTH},
    )
    month = (await client.get(f"/v1/hr/payroll/{MONTH}", headers=owner.headers)).json()
    assert month["status"] == "locked" and month["posted"] is True
    assert (await client.get(url, headers=owner.headers)).json()["paidInPayroll"] is True


async def test_pan_and_bank_are_only_the_persons_and_hrs(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, asha, _ = await _company(client, mailbox)
    version = (await client.get("/v1/hr/records", headers=owner.headers)).json()["records"][
        "employee"
    ][2]["version"]
    data = {
        **_employee("emp-003", "Asha", "asha@example.com", "emp-002", 50000),
        "pan": "ABCDE1234F",
        "uan": "100000000001",
        "bankName": "Test Bank",
        "bankAccountLast4": "0042",
    }
    assert (await _save(client, owner.headers, "employee", "emp-003", data, version)).is_success
    assert (await _records(client, asha, "employee"))["emp-003"]["pan"] == "ABCDE1234F"
    assert "pan" not in (await _records(client, ravi, "employee"))["emp-003"]
    month = (await client.get(f"/v1/hr/payroll/{MONTH}", headers=owner.headers)).json()
    assert _line(month, "emp-003")["bank"] == "Test Bank ending 0042"


async def test_a_month_locked_before_payslips_were_kept_is_run_from_the_portfolio(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, *_ = await _company(client, mailbox)
    old = {"id": f"pay-{MONTH}", "month": MONTH, "status": "locked", "gross": 1}
    async with AsyncSession(admin_engine) as db, db.begin():
        await db.execute(
            text("SELECT set_config('app.tenant_id', :tenant, true)"),
            {"tenant": str(owner.tenant_id)},
        )
        user = await db.scalar(text("SELECT min(id) FROM users"))
        db.add(
            HrRecord(
                updated_by=user,
                tenant_id=int(owner.tenant_id),
                kind="payroll_run",
                key=old["id"],
                subject="company",
                data=old,
            )
        )
    posted = await client.post(
        f"/v1/portfolio/companies/{owner.tenant_id}/payroll",
        headers=owner.headers,
        json={"month": MONTH},
    )
    assert posted.status_code < 300, posted.text
    month = (await client.get(f"/v1/hr/payroll/{MONTH}", headers=owner.headers)).json()
    assert month["status"] == "locked" and month["posted"] is True and month["lines"]
    assert (await _records(client, owner.headers, "payroll_run"))[old["id"]]["gross"] > 1
