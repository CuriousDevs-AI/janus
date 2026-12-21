"""What "Needs you" counts is what the reader can decide; it names only who may decide the rest."""

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.portfolio.periods import today_ist
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_finance_funds import LARGE, LINE, SMALL
from tests.test_finance_records import _invoice, _key
from tests.test_workflow_crm import _sql
from tests.test_workflow_runner import TASK, _company, _post, _workflow


async def _needs(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> list[tuple[str, int, str | None]]:
    summary = await client.get("/v1/portfolio/summary", headers=headers)
    assert summary.status_code == 200, summary.text
    [company] = summary.json()["companies"]
    return [(a["kind"], a["count"], a["waitingFor"]) for a in company["approvals"]]


async def test_needs_you_counts_only_what_the_reader_decides(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, _ = await _company(client, mailbox)
    today = today_ist().isoformat()
    person = {"title": "Staff", "department": "Sales", "status": "active"}
    seeded = await client.post(
        "/v1/hr/records/seed",
        headers=owner.headers,
        json={
            "records": {
                "employee": [
                    {**person, "id": "emp-001", "name": "Owner", "email": "owner@example.com"},
                    {**person, "id": "emp-002", "name": "Asha", "email": "asha@example.com"},
                ],
                "leave": [
                    {
                        "id": "leave-1",
                        "employeeId": "emp-002",
                        "managerId": "emp-001",
                        "from": today,
                        "to": today,
                        "status": "pending",
                    }
                ],
            }
        },
    )
    assert seeded.status_code == 200, seeded.text
    # Two runs wait for approval: one of a CRM & Sales workflow, one made in no workspace.
    [(crm,)] = await _sql(
        admin_engine,
        "SELECT id FROM business_workspaces WHERE tenant_id = :t AND workspace_type = 'crm_sales'",
        t=owner.tenant_id,
    )
    steps = [{"id": "ok", "module": "business", "action": "approval"}, _post("Go ahead"), TASK]
    for name, workspace in (("CRM follow-up", int(crm)), ("Lead follow-up", None)):
        workflow = await _workflow(
            client, owner, steps, requiresApproval=True, workspaceId=workspace, name=name
        )
        run = await client.post(f"/v1/business/automations/{workflow}/run", headers=owner.headers)
        assert run.status_code == 202 and run.json()["status"] == "pending_approval", run.text

    finance = await accept_new(
        client, await invite(client, mailbox, owner, "fm@example.com", "finance_manager")
    )
    raiser = await accept_new(
        client, await invite(client, mailbox, owner, "fm2@example.com", "finance_manager")
    )
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "People lead", "permissions": ["hr:approve", "portfolio:read"]},
    )
    assert role.status_code == 201, role.text
    people_lead = await accept_new(
        client, await invite(client, mailbox, owner, "lead@example.com", "People lead")
    )
    invoice = await _invoice(client, owner)
    raised = await client.post(
        f"/v1/finance/invoices/{invoice['id']}/credit-notes",
        headers={**raiser, **_key("cn-raiser")},
        json={"amount_paise": 100000, "kind": "credit", "reason": "Short", "noted_on": today},
    )
    assert raised.status_code == 201, raised.text

    # The Owner decides everything.
    assert await _needs(client, owner.headers) == [
        ("leave", 1, None),
        ("credit_notes", 1, None),
        ("workflow_runs", 2, None),
    ]
    # A Finance manager: no leave (no hr:approve), and only the runs of workflows she can open.
    assert await _needs(client, finance) == [("credit_notes", 1, None), ("workflow_runs", 1, None)]
    # hr:approve alone decides nobody's leave: this request names the Owner, not her.
    assert await _needs(client, people_lead) == []
    # Who raised the credit note may not decide it: it waits for the other two Finance approvers,
    # never for her.
    assert await _needs(client, raiser) == [
        ("workflow_runs", 1, None),
        ("credit_notes_elsewhere", 1, "Member, Owner"),
    ]


async def test_leave_and_claims_count_for_who_the_server_lets_decide_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "People lead", "permissions": ["hr:approve", "portfolio:read"]},
    )
    assert role.status_code == 201, role.text
    lead, other = [
        await accept_new(client, await invite(client, mailbox, owner, email, "People lead"))
        for email in ("lead@example.com", "other@example.com")
    ]
    today = today_ist().isoformat()
    person = {"title": "Staff", "department": "Sales", "status": "active"}
    leave = {"from": today, "to": today, "status": "pending", "managerId": "emp-001"}
    claim = {"category": "Travel", "amount": 500, "submittedAt": today}
    records = {
        "employee": [
            {**person, "id": "emp-001", "name": "Owner", "email": "owner@example.com"},
            {**person, "id": "emp-002", "name": "Lead", "email": "Lead@example.com"},
            {**person, "id": "emp-003", "name": "Asha", "managerId": "emp-002"},
            {**person, "id": "emp-004", "name": "Ravi", "managerId": "emp-001"},
            {**person, "id": "emp-005", "name": "Other", "email": "other@example.com"},
        ],
        "leave": [
            # Her report's, one that names her as an approver, her own, and someone else's.
            {**leave, "id": "leave-1", "employeeId": "emp-003"},
            {
                **leave,
                "id": "leave-2",
                "employeeId": "emp-004",
                "route": [{"kind": "person", "id": "emp-002"}],
            },
            {**leave, "id": "leave-3", "employeeId": "emp-002"},
            {**leave, "id": "leave-4", "employeeId": "emp-004"},
        ],
        "expense": [
            # Her report's, one she already passed to HR, and someone else's.
            {**claim, "id": "exp-1", "employeeId": "emp-003", "status": "manager_review"},
            {**claim, "id": "exp-2", "employeeId": "emp-003", "status": "hr_review"},
            {**claim, "id": "exp-3", "employeeId": "emp-004", "status": "manager_review"},
        ],
    }
    seeded = await client.post(
        "/v1/hr/records/seed", headers=owner.headers, json={"records": records}
    )
    assert seeded.status_code == 200, seeded.text

    assert await _needs(client, owner.headers) == [("leave", 4, None), ("claims", 3, None)]
    assert await _needs(client, lead) == [("leave", 2, None), ("claims", 1, None)]
    assert await _needs(client, other) == []

    # The same as the server decides: she may approve what was counted, and nothing else was.
    async def approve(headers: dict[str, str], row: dict[str, object]) -> int:
        saved = await client.put(
            f"/v1/hr/records/leave/{row['id']}",
            headers=headers,
            json={"data": {**row, "status": "approved"}, "expected_version": 1},
        )
        return saved.status_code

    first, named, _, not_hers = records["leave"]
    assert await approve(other, first) == 403
    assert await approve(lead, not_hers) == 403
    assert [await approve(lead, row) for row in (first, named)] == [200, 200]


async def test_a_request_the_reader_raised_is_not_theirs_to_decide(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    second = await accept_new(
        client, await invite(client, mailbox, owner, "second@example.com", role="owner")
    )
    third = await accept_new(
        client, await invite(client, mailbox, owner, "third@example.com", role="owner")
    )
    line = await client.post("/v1/finance/budget-lines", headers=owner.headers, json=LINE)
    assert line.status_code == 201, line.text
    for body in (SMALL, LARGE):
        raised = await client.post(
            "/v1/finance/fund-requests",
            headers={**owner.headers, **_key(body["key"])},
            json=body,
        )
        assert raised.status_code == 201, raised.text
    change = await client.post(
        "/v1/it/changes",
        headers=owner.headers,
        json={"title": "Move the mail server", "risk": "low"},
    )
    assert change.status_code == 201, change.text

    assert await _needs(client, owner.headers) == []
    assert await _needs(client, second) == [("funds", 2, None), ("it_changes", 1, None)]
    # Past the owner's limit a second person decides: not the one who approved it as the owner.
    step = await client.post("/v1/finance/fund-requests/fund-large/owner-approve", headers=second)
    assert step.status_code == 200 and step.json()["status"] == "awaiting_finance", step.text
    assert await _needs(client, second) == [("funds", 1, None), ("it_changes", 1, None)]
    assert await _needs(client, third) == [("funds", 2, None), ("it_changes", 1, None)]


async def test_a_switched_off_workspace_asks_nobody_to_decide(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _ = await _company(client, mailbox)
    second = await accept_new(
        client, await invite(client, mailbox, owner, "second@example.com", role="owner")
    )
    today = today_ist().isoformat()
    person = {"title": "Staff", "department": "Sales", "status": "active"}
    seeded = await client.post(
        "/v1/hr/records/seed",
        headers=owner.headers,
        json={
            "records": {
                "employee": [
                    {**person, "id": "emp-001", "name": "Owner", "email": "owner@example.com"},
                    {**person, "id": "emp-002", "name": "Asha", "email": "asha@example.com"},
                ],
                "leave": [
                    {
                        "id": "leave-1",
                        "employeeId": "emp-002",
                        "managerId": "emp-001",
                        "from": today,
                        "to": today,
                        "status": "pending",
                    }
                ],
            }
        },
    )
    assert seeded.status_code == 200, seeded.text
    change = await client.post(
        "/v1/it/changes", headers=second, json={"title": "Move the mail server", "risk": "low"}
    )
    assert change.status_code == 201, change.text
    assert await _needs(client, owner.headers) == [("leave", 1, None), ("it_changes", 1, None)]

    ids = {}
    for kind in ("it_infrastructure", "hr_people"):
        made = await client.post("/v1/workspaces", headers=owner.headers, json={"type": kind})
        assert made.status_code in (200, 201), made.text
        ids[kind] = made.json()["id"]
        off = await client.post(f"/v1/workspaces/{ids[kind]}/deactivate", headers=owner.headers)
        assert off.status_code == 204, off.text
    assert await _needs(client, owner.headers) == []
    refused = await client.post(
        f"/v1/it/changes/{change.json()['id']}/decision",
        headers=owner.headers,
        json={"approve": True},
    )
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "workspace_inactive"
    on = await client.post("/v1/workspaces", headers=owner.headers, json={"type": "hr_people"})
    assert on.status_code == 201 and on.json()["id"] == ids["hr_people"], on.text
    assert await _needs(client, owner.headers) == [("leave", 1, None)]
