"""A workspace switched off keeps its records, and switching it on again brings them back. While it
is off the server refuses its routes for everyone and its workflows do not run."""

import os
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from janus_api.business.engine import run_once
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

PROJECT = {
    "external_key": "prj-9",
    "name": "Depot fit-out",
    "client": "Shree Traders",
    "status": "active",
    "budget": "10000.00",
    "start_on": "2026-10-01",
    "end_on": "2026-12-15",
}


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """The worker's own restricted database login, as the real worker runs."""
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_a_workspace_is_switched_off_and_on_without_losing_anything(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    made = await client.post("/v1/workspaces", headers=owner.headers, json={"type": "hr_people"})
    assert made.status_code == 201, made.text
    hr = made.json()["id"]
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    refused = await client.post(f"/v1/workspaces/{hr}/deactivate", headers=rep)
    assert refused.status_code == 403

    off = await client.post(f"/v1/workspaces/{hr}/deactivate", headers=owner.headers)
    assert off.status_code == 204, off.text
    kinds = {w["type"] for w in (await client.get("/v1/workspaces", headers=owner.headers)).json()}
    assert "hr_people" not in kinds
    again = await client.post(f"/v1/workspaces/{hr}/deactivate", headers=owner.headers)
    assert again.status_code == 404

    on = await client.post("/v1/workspaces", headers=owner.headers, json={"type": "hr_people"})
    assert on.status_code == 201 and on.json()["id"] == hr


async def test_a_switched_off_workspace_refuses_its_routes_and_pauses_its_workflows(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/workspaces", headers=owner.headers, json={"type": "projects_delivery"}
    )
    assert made.status_code == 201, made.text
    projects = made.json()["id"]
    project = await client.post("/v1/project-records", headers=owner.headers, json=PROJECT)
    assert project.status_code == 201, project.text
    channel = await client.post("/v1/team/channels", headers=owner.headers, json={"name": "site"})
    assert channel.status_code == 201, channel.text
    workflow = await client.post(
        "/v1/business/automations",
        headers=owner.headers,
        json={
            "name": "Site note",
            "trigger": {"type": "manual"},
            "workspace": "projects_delivery",
            "actions": [
                {
                    "id": "notify",
                    "module": "communication",
                    "action": "send_notification",
                    "config": {"channel": "site", "message": "Site visit due"},
                }
            ],
        },
    )
    assert workflow.status_code == 201, workflow.text
    flow = workflow.json()["id"]
    published = await client.post(
        f"/v1/business/automations/{flow}/publish",
        headers=owner.headers,
        json={"changeNote": "First"},
    )
    assert published.status_code == 200, published.text
    run = await client.post(f"/v1/business/automations/{flow}/run", headers=owner.headers)
    assert run.status_code == 202, run.text
    if run.json()["status"] == "pending_approval":
        approve = f"/v1/business/automations/executions/{run.json()['id']}/approve"
        assert (await client.post(approve, headers=owner.headers)).status_code == 200

    # Who opens it comes from role permissions plus extra access: here, the Owner alone.
    listed = (await client.get("/v1/workspaces", headers=owner.headers)).json()
    entry = next(item for item in listed if item["type"] == "projects_delivery")
    assert entry["access"]["canOpen"] is True and entry["access"]["people"] == 1

    off = await client.post(f"/v1/workspaces/{projects}/deactivate", headers=owner.headers)
    assert off.status_code == 204, off.text
    refused = await client.get("/v1/project-records", headers=owner.headers)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "workspace_inactive"
    store = await client.get("/v1/workspace-state/janus.projects.v1", headers=owner.headers)
    assert store.status_code == 403
    # Its waiting run stays waiting while the workspace is off.
    assert await run_once(worker) is False
    everything = await client.get("/v1/workspaces?include=all", headers=owner.headers)
    assert {w["type"]: w["status"] for w in everything.json()}["projects_delivery"] == "inactive"

    on = await client.post(
        "/v1/workspaces", headers=owner.headers, json={"type": "projects_delivery"}
    )
    assert on.status_code == 201, on.text
    back = await client.get("/v1/project-records", headers=owner.headers)
    assert back.status_code == 200, back.text
    assert await run_once(worker) is True


async def test_customer_calls_are_switched_off_with_crm_and_sales(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "calls-off"},
        json={"name": "Meera Traders", "phone": "9876500011"},
    )
    assert lead.status_code == 201, lead.text
    calls = f"/v1/contacts/{lead.json()['customerId']}/calls"
    listed = (await client.get("/v1/workspaces", headers=owner.headers)).json()
    crm = next(item["id"] for item in listed if item["type"] == "crm_sales")
    off = await client.post(f"/v1/workspaces/{crm}/deactivate", headers=owner.headers)
    assert off.status_code == 204, off.text
    for method in ("GET", "POST"):
        refused = await client.request(method, calls, headers=owner.headers, json={})
        assert refused.status_code == 403, (method, refused.text)
        assert refused.json()["error"]["code"] == "workspace_inactive"
    on = await client.post("/v1/workspaces", headers=owner.headers, json={"type": "crm_sales"})
    assert on.status_code == 201, on.text
    assert (await client.get(calls, headers=owner.headers)).json() == []


async def test_only_whoever_manages_workspaces_lists_the_switched_off_ones(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep2@example.com"))
    assert (await client.get("/v1/workspaces?include=all", headers=rep)).status_code == 403
    assert (await client.get("/v1/workspaces", headers=rep)).status_code == 200
