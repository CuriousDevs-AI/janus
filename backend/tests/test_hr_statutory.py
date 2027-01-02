"""What a month's payroll owes the government, and recording its filings in the one register."""

from datetime import date, timedelta

import httpx

from tests.conftest import Mailbox
from tests.test_hr_payroll_run import LAST, MONTH, _records, _step
from tests.test_hr_records import _company, _save


async def _month(client: httpx.AsyncClient, headers) -> dict:
    found = await client.get(f"/v1/hr/statutory/{MONTH}", headers=headers)
    assert found.status_code == 200, found.text
    return found.json()


async def test_the_figures_are_the_payslips_own(client: httpx.AsyncClient, mailbox: Mailbox):
    owner, ravi, asha, _ = await _company(client, mailbox)
    for headers in (ravi, asha):
        refused = await client.get(f"/v1/hr/statutory/{MONTH}", headers=headers)
        assert refused.status_code == 403
    rows = (await client.get("/v1/hr/records", headers=owner.headers)).json()["records"]["employee"]
    row = next(item for item in rows if item["key"] == "emp-003")
    data = {**row["data"], "salaryMonthly": 20000, "branch": "Pune", "uan": "100000000001"}
    data |= {"esiNumber": "3100000001", "salaryHistory": []}
    saved = await _save(client, owner.headers, "employee", "emp-003", data, row["version"])
    assert saved.is_success, saved.text
    # Their own number is theirs and HR's, not their manager's.
    assert (await _records(client, asha, "employee"))["emp-003"]["esiNumber"] == "3100000001"
    assert "esiNumber" not in (await _records(client, ravi, "employee"))["emp-003"]

    month = await _month(client, owner.headers)
    payroll = (await client.get(f"/v1/hr/payroll/{MONTH}", headers=owner.headers)).json()
    line = next(x for x in month["lines"] if x["employeeId"] == "emp-003")
    # Basic is half the pay; the employer's 12% is split between pension and fund.
    assert line["pf"] == {
        "wages": 10000,
        "employee": 1200,
        "employer": 367,
        "eps": 833,
        "edli": 50,
        "admin": 50,
    }
    assert (line["esi"], line["esiEmployer"]) == (150, 650)
    assert (line["uan"], line["esiNumber"]) == ("100000000001", "3100000001")
    assert line["ptState"] == "Maharashtra" and line["pt"] in (200, 300)
    # Nobody's number is made up, and the totals are payroll's.
    others = [x for x in month["lines"] if x["employeeId"] != "emp-003"]
    assert others and all(x["uan"] is None and x["esiNumber"] is None for x in others)
    for name in ("esi", "pt"):
        assert sum(x[name] for x in month["lines"]) == sum(x[name] for x in payroll["lines"])
    assert month["pfTotal"]["employee"] == sum(x["pf"] for x in payroll["lines"])
    assert month["pfTotal"]["admin"] == 500
    # Nothing counts for the quarter until the month is locked.
    assert all(q["monthsLocked"] == 0 and q["tds"] == 0 for q in month["quarters"])
    for step in ("start", "submit", "approve", "lock"):
        assert (await _step(client, owner.headers, step)).status_code == 200
    after = await _month(client, owner.headers)
    quarter = after["quarters"][(LAST.month - 4) % 12 // 3]
    assert quarter["monthsLocked"] == 1
    assert quarter["tds"] == sum(x["tds"] or 0 for x in after["lines"])
    assert after["lines"] == month["lines"]


async def test_a_filing_is_filed_only_once_someone_records_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, asha, _ = await _company(client, mailbox)
    filings = (await _month(client, owner.headers))["filings"]
    assert filings and all(x["status"] != "filed" and x["filedOn"] is None for x in filings)
    url = f"/v1/hr/statutory/filings/pf_{MONTH}"
    body = {"filedOn": f"{MONTH}-28", "acknowledgement": "TRRN-1", "paid": 4321}
    assert (await client.put(url, headers=asha, json=body)).status_code == 403
    early = await client.put(url, headers=owner.headers, json={"filedOn": "2020-01-01"})
    assert early.status_code == 422
    assert (await client.put(url, headers=owner.headers, json=body)).status_code == 204
    again = await client.put(url, headers=owner.headers, json={**body, "paid": 1})
    assert again.status_code == 409
    pf = next(x for x in (await _month(client, owner.headers))["filings"] if x["key"][:3] == "pf_")
    assert (pf["status"], pf["paid"], pf["acknowledgement"]) == ("filed", 4321, "TRRN-1")

    # The Portfolio has the same record.
    plan = {"gstin": None, "gstFiling": "none", "tds": False, "pfEsi": True, "company": False}
    company = f"/v1/portfolio/companies/{owner.tenant_id}"
    assert (await client.put(f"{company}/compliance", headers=owner.headers, json=plan)).is_success
    register = await client.get("/v1/portfolio/compliance/register", headers=owner.headers)
    row = next(x for x in register.json() if x["key"] == f"pf_{MONTH}")
    assert row["filedOn"] == f"{MONTH}-28"

    assert (await client.delete(url, headers=owner.headers)).status_code == 204
    assert (await client.delete(url, headers=owner.headers)).status_code == 404
    pf = next(x for x in (await _month(client, owner.headers))["filings"] if x["key"][:3] == "pf_")
    assert pf["status"] != "filed"
    wrong = await client.put(
        f"/v1/hr/statutory/filings/gstr1_{MONTH}", headers=owner.headers, json=body
    )
    assert wrong.status_code == 422


async def test_the_years_list_has_what_is_due_and_what_was_recorded(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _, asha, _ = await _company(client, mailbox)
    url = "/v1/hr/statutory/filings"
    assert (await client.get(url, headers=asha)).status_code == 403

    async def rows() -> tuple[dict[str, dict], list[str]]:
        found = (await client.get(url, headers=owner.headers)).json()
        return {x["key"]: x for x in found["filings"]}, found["lockedMonths"]

    found, locked = await rows()
    now, older = f"{date.today():%Y-%m}", f"{LAST - timedelta(days=40):%Y-%m}"
    # Only the month just over and this one: Janus cannot tell what an earlier month owed.
    assert {x["month"] for x in found.values()} == {MONTH, now} and locked == []
    month = await _month(client, owner.headers)
    assert found[f"pf_{MONTH}"] == next(x for x in month["filings"] if x["key"] == f"pf_{MONTH}")
    for step in ("start", "submit", "approve", "lock"):
        assert (await _step(client, owner.headers, step)).status_code == 200
    # One recorded for an earlier month is listed all the same.
    made = await client.put(
        f"{url}/pf_{older}", headers=owner.headers, json={"filedOn": f"{older}-28"}
    )
    assert made.status_code == 204, made.text
    found, locked = await rows()
    assert locked == [MONTH]
    assert [k for k in found if k.endswith(older)] == [f"pf_{older}"]
    assert found[f"pf_{older}"]["status"] == "filed" and found[f"pf_{older}"]["amount"] == 0
