"""What "Needs you" counts is what the reader can decide; it names only who may decide the rest."""

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.portfolio.periods import today_ist
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite
from tests.test_finance_records import _invoice, _key
from tests.test_workflow_crm import _sql
from tests.test_workflow_runner import TASK, _company, _post, _workflow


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

    async def needs(headers: dict[str, str]) -> list[tuple[str, int, str | None]]:
        summary = await client.get("/v1/portfolio/summary", headers=headers)
        assert summary.status_code == 200, summary.text
        [company] = summary.json()["companies"]
        return [(a["kind"], a["count"], a["waitingFor"]) for a in company["approvals"]]

    # The Owner decides everything.
    assert await needs(owner.headers) == [
        ("leave", 1, None),
        ("credit_notes", 1, None),
        ("workflow_runs", 2, None),
    ]
    # A Finance manager: no leave (no hr:approve), and only the runs of workflows she can open.
    assert await needs(finance) == [("credit_notes", 1, None), ("workflow_runs", 1, None)]
    # Approving leave is not deciding money or workflow runs.
    assert await needs(people_lead) == [("leave", 1, None)]
    # Who raised the credit note may not decide it: it waits for the other two Finance approvers,
    # never for her.
    assert await needs(raiser) == [
        ("workflow_runs", 1, None),
        ("credit_notes_elsewhere", 1, "Member, Owner"),
    ]
