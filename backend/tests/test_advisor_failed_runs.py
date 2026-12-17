"""The Advisor's failed-run incidents show a reader only the runs the Workflows page shows them."""

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_workflow_crm import _drain, _flow, _lead, _member, _sql, _step
from tests.test_workflow_runner import worker  # noqa: F401


async def test_failed_runs_follow_the_workflows_page_rules(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "priya@example.com", "manager")
    )
    priya = await _member(client, owner, "priya@example.com")
    me = await _member(client, owner, "owner@example.com")
    [(crm,)] = await _sql(
        admin_engine,
        "SELECT id FROM business_workspaces WHERE tenant_id = :t AND workspace_type = 'crm_sales'",
        t=owner.tenant_id,
    )
    # A workflow made in CRM & Sales whose run fails, naming a person in its name and its error.
    await _flow(
        client,
        manager,
        "Escalate to Asha Rao",
        {"type": "lead_created"},
        [_step("assign", "assign_owner", {"ownerId": priya["user_id"]})],
        ownerId=int(me["user_id"]),
        workspaceId=int(crm),
    )
    demoted = await client.patch(
        f"/v1/members/{priya['id']}", headers=owner.headers, json={"role": "agent"}
    )
    assert demoted.status_code == 200, demoted.text
    lead = await _lead(client, owner, "fail-scope")
    await _sql(admin_engine, "UPDATE leads SET owner_id = NULL WHERE id = :id", id=int(lead["id"]))
    assert await _drain(worker) == 1

    for name, permissions in (
        ("Workflow builder", ["automations:manage", "portfolio:read", "reports:read"]),
        (
            "CRM workflow builder",
            ["automations:manage", "portfolio:read", "reports:read", "leads:read_own"],
        ),
    ):
        made = await client.post(
            "/v1/roles", headers=owner.headers, json={"name": name, "permissions": permissions}
        )
        assert made.status_code == 201, made.text
    builder = await accept_new(
        client, await invite(client, mailbox, owner, "builder@example.com", "Workflow builder")
    )
    crm_builder = await accept_new(
        client, await invite(client, mailbox, owner, "crm@example.com", "CRM workflow builder")
    )
    finance = await accept_new(
        client, await invite(client, mailbox, owner, "fm@example.com", "finance_manager")
    )

    async def seen(headers: dict[str, str]) -> tuple[int, list[str]]:
        runs = await client.get("/v1/business/automations/executions", headers=headers)
        assert runs.status_code == 200, runs.text
        advice = await client.get("/v1/business/advisor", headers=headers)
        assert advice.status_code == 200, advice.text
        return len(runs.json()), [item["name"] for item in advice.json()["failedRuns"]]

    # The Owner sees the failed run on the Workflows page and among the Advisor's incidents.
    assert await seen(owner.headers) == (1, ["Escalate to Asha Rao"])
    # Building workflows without opening CRM & Sales: neither lists that workspace's runs.
    assert await seen(builder) == (0, [])
    # Opening CRM & Sales as well: both list it.
    assert await seen(crm_builder) == (1, ["Escalate to Asha Rao"])
    # An approver who does not build workflows sees only runs waiting for a decision there.
    assert await seen(finance) == (0, [])
