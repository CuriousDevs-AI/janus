import httpx

from janus_api.business import engine
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def _workflow(client: httpx.AsyncClient, headers: dict[str, str], name: str, **extra) -> dict:
    created = await client.post(
        "/v1/business/automations",
        headers=headers,
        json={"name": name, "trigger": {"type": "manual"}, "actions": [], **extra},
    )
    assert created.status_code == 201, created.text
    return created.json()


async def test_workflows_are_filed_moved_and_unfiled_with_folders(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    sales = await client.post(
        "/v1/business/automation-folders", headers=owner.headers, json={"name": "Sales"}
    )
    assert sales.status_code == 201, sales.text
    folder = sales.json()["id"]
    again = await client.post(
        "/v1/business/automation-folders", headers=owner.headers, json={"name": "sales"}
    )
    assert again.status_code == 409

    filed = await _workflow(client, owner.headers, "Follow-ups", folderId=int(folder))
    assert filed["folderId"] == folder
    loose = await _workflow(client, owner.headers, "Reminders")
    assert loose["folderId"] is None

    moved = await client.post(
        f"/v1/business/automations/{loose['id']}/folder",
        headers=owner.headers,
        json={"folderId": int(folder)},
    )
    assert moved.status_code == 200 and moved.json()["folderId"] == folder
    # Moving keeps the workflow as it was; it does not turn it back into a draft.
    assert moved.json()["status"] == loose["status"]
    listed = (await client.get("/v1/business/automation-folders", headers=owner.headers)).json()
    assert listed == [{"id": folder, "name": "Sales", "count": 2}]

    removed = await client.delete(
        f"/v1/business/automation-folders/{folder}", headers=owner.headers
    )
    assert removed.status_code == 204
    workflows = (await client.get("/v1/business/automations", headers=owner.headers)).json()
    assert {item["name"]: item["folderId"] for item in workflows} == {
        "Follow-ups": None,
        "Reminders": None,
    }

    missing = await client.post(
        f"/v1/business/automations/{loose['id']}/folder",
        headers=owner.headers,
        json={"folderId": int(folder)},
    )
    assert missing.status_code == 404


async def test_templates_start_by_hand_and_only_automation_managers_change_folders(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    templates = (
        await client.get("/v1/business/automation-templates", headers=owner.headers)
    ).json()
    assert len(templates) >= 3
    # Every template runs as it is once its channel or project is chosen: no step Janus refuses.
    for item in templates:
        assert item["trigger"]["type"] in engine.EVENT_TRIGGERS
        assert not engine.refusals(item["steps"])
        if not item["needs"]:
            # Templates that need nothing chosen are ready as they are.
            assert engine.problems(item["trigger"], item["steps"]) == []
        else:
            # Choosing what each one needs is all that is left.
            assert set(item["needs"]) <= {"channel", "project", "owner"}

    refused = await client.post(
        "/v1/business/automation-folders", headers=agent, json={"name": "Mine"}
    )
    assert refused.status_code == 403


async def test_the_editor_catalog_offers_what_runs(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    catalog = (await client.get("/v1/business/automation-catalog", headers=owner.headers)).json()
    # The editor's triggers are the runner's own registry, so they cannot drift apart.
    assert [trigger["type"] for trigger in catalog["triggers"]] == list(engine.TRIGGERS)
    assert set(engine.EVENT_TRIGGERS) >= {
        "lead_created",
        *engine.DEAL_TRIGGERS,
        *engine.QUOTE_TRIGGERS,
        *engine.CHAT_TRIGGERS,
    }
    deal = next(t for t in catalog["triggers"] if t["type"] == "deal_won")
    assert deal["record"] == "deal" and deal["gives"] == ["deal", "lead"]
    lead = next(t for t in catalog["triggers"] if t["type"] == "lead_created")
    assert lead["filters"] == ["sources", "workspaceId", "owner"]
    steps = {a["type"]: a for a in catalog["actions"]}
    assert steps["assign_owner"]["needs"] == "lead"
    assert steps["send_chat_message"]["needs"] == "chat" and steps["send_chat_message"]["outbound"]
    assert {"condition", "wait"} <= set(steps)
    assert [c["value"] for c in catalog["choices"]["leadStageTargets"]] == [
        "new",
        "contacted",
        "qualified",
        "lost",
    ]
    assert {f["key"] for f in catalog["fields"]["deal"]} >= {"name", "amount", "stage", "owner"}
    assert {"crm_sales", "hr_people"} <= {module["id"] for module in catalog["modules"]}
    assert any(module["connected"] for module in catalog["modules"])
    types = {action["type"] for action in catalog["actions"]}
    assert {"approval", "send_notification", "create_task"} <= types
