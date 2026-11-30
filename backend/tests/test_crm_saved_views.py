"""Saved views are each person's own, keep only filters, and replace by name."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def test_saved_views_are_private_and_keep_only_filters(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))

    saved = await client.post(
        "/v1/crm/views",
        headers=owner.headers,
        json={
            "list": "leads",
            "name": "My overdue",
            "query": "?owner=me&followUp=overdue&workspace=crm-sales&after=55",
        },
    )
    assert saved.status_code == 201, saved.text
    view = saved.json()
    # Where the page was (workspace, page cursor) is not part of a view.
    assert view["query"] == "owner=me&followUp=overdue"

    again = await client.post(
        "/v1/crm/views",
        headers=owner.headers,
        json={"list": "leads", "name": "My overdue", "query": "owner=me"},
    )
    assert again.json()["id"] == view["id"] and again.json()["query"] == "owner=me"

    mine = (await client.get("/v1/crm/views?list=leads", headers=owner.headers)).json()
    assert [v["name"] for v in mine] == ["My overdue"]
    assert (await client.get("/v1/crm/views?list=deals", headers=owner.headers)).json() == []
    # Nobody else sees or removes it.
    assert (await client.get("/v1/crm/views?list=leads", headers=agent)).json() == []
    gone = await client.delete(f"/v1/crm/views/{view['id']}", headers=agent)
    assert gone.status_code == 404
    removed = await client.delete(f"/v1/crm/views/{view['id']}", headers=owner.headers)
    assert removed.status_code == 204
    assert (await client.get("/v1/crm/views?list=leads", headers=owner.headers)).json() == []
