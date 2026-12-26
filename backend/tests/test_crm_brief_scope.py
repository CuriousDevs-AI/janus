"""/v1/me offers only the CRM workspaces a person may use (T-crm-sales-197)."""

import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_plugins import crms


async def _offered(client: httpx.AsyncClient, who: dict[str, str]) -> list[str]:
    return [c["id"] for c in (await client.get("/v1/me", headers=who)).json()["crms"]]


async def test_me_offers_only_the_crm_workspaces_a_person_may_use(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    agent = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    # A workspace nobody was added to is open to everyone with CRM access.
    assert await _offered(client, agent) == [sales, exports]

    async def add(crm: str, who: dict[str, str]) -> None:
        user = (await client.get("/v1/me", headers=who)).json()["user"]["id"]
        added = await client.post(
            f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json={"userId": user}
        )
        assert added.status_code == 201, added.text

    await add(sales, owner.headers)
    assert await _offered(client, agent) == [exports]
    await add(exports, owner.headers)
    assert await _offered(client, agent) == []
    await add(exports, agent)
    assert await _offered(client, agent) == [exports]
    # Whoever sees the whole company still has every workspace, member or not.
    assert await _offered(client, owner.headers) == [sales, exports]
    assert await _offered(client, admin) == [sales, exports]

    # Their one workspace is what the Add dialogs send: the default one is not theirs.
    for path, key, phone in [("leads", "l-1", "9000001001"), ("customers", "c-1", "9000001002")]:
        made = await client.post(
            f"/v1/{path}?crm_id={exports}",
            headers={**agent, "Idempotency-Key": key},
            json={"name": "Asha", "phone": phone},
        )
        assert made.status_code == 201, made.text
