"""Workflows belong to the workspace they are made in, and each offers its own triggers."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import signup


async def test_each_workspace_lists_its_own_workflows_and_triggers(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    for kind in ("crm_sales", "hr_people"):
        on = await client.post("/v1/workspaces", headers=owner.headers, json={"type": kind})
        assert on.status_code in (201, 409), on.text

    async def make(name: str, trigger: str, workspace: str | None) -> str:
        made = await client.post(
            "/v1/business/automations",
            headers=owner.headers,
            json={
                "name": name,
                "trigger": {"type": trigger},
                "actions": [],
                **({"workspace": workspace} if workspace else {}),
            },
        )
        assert made.status_code == 201, made.text
        return str(made.json()["id"])

    crm = await make("New lead welcome", "lead_created", "crm_sales")
    hr = await make("Monthly HR check", "manual", "hr_people")
    old = await make("Older deal alert", "deal_won", None)

    def ids(module: str | None) -> set[str]:
        return {w["id"] for w in listed[module]}

    listed = {}
    for module in ("crm_sales", "hr_people", None):
        got = await client.get(
            "/v1/business/automations" + (f"?module={module}" if module else ""),
            headers=owner.headers,
        )
        assert got.status_code == 200, got.text
        listed[module] = got.json()
    assert ids("crm_sales") == {crm, old}
    assert ids("hr_people") == {hr}
    assert ids(None) == {crm, hr, old}

    hr_catalog = (
        await client.get("/v1/business/automation-catalog?module=hr_people", headers=owner.headers)
    ).json()
    # Starting by hand or on a schedule fits every workspace.
    assert [t["type"] for t in hr_catalog["triggers"]] == ["manual", "schedule"]
    crm_catalog = (
        await client.get("/v1/business/automation-catalog?module=crm_sales", headers=owner.headers)
    ).json()
    types = {t["type"] for t in crm_catalog["triggers"]}
    assert "deal_won" in types and "ticket_created" not in types and "spend_requested" not in types
