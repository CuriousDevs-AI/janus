"""A workspace switched off keeps its records, and switching it on again brings them back."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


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
