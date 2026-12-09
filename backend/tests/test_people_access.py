import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def test_people_show_when_they_were_last_active_and_access_changes_read_in_words(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    await accept_new(client, await invite(client, mailbox, owner, "meera@example.com"))
    await client.post(
        "/v1/invitations",
        headers=owner.headers,
        json={"email": "late@example.com", "role": "agent"},
    )
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    by_email = {item["email"]: item for item in members}
    assert by_email["owner@example.com"]["last_active_at"] is not None
    assert by_email["meera@example.com"]["last_active_at"] is not None
    meera = by_email["meera@example.com"]["id"]

    changed = await client.patch(
        f"/v1/members/{meera}", headers=owner.headers, json={"role": "manager"}
    )
    assert changed.status_code == 200, changed.text
    given = await client.put(
        f"/v1/members/{meera}/workspace-access",
        headers=owner.headers,
        json={"permissions": ["stock:adjust"]},
    )
    assert given.status_code == 200, given.text
    team = await client.post("/v1/teams", headers=owner.headers, json={"name": "Dispatch"})
    assert team.status_code == 201, team.text
    added = await client.put(
        f"/v1/teams/{team.json()['id']}/members/{meera}", headers=owner.headers
    )
    assert added.status_code == 204, added.text

    # Access history is the audit log's People & access area, worded with names.
    log = await client.get("/v1/audit/events?area=people", headers=owner.headers)
    assert log.status_code == 200, log.text
    lines = [f"{item['who']} {item['what']}" for item in log.json()["events"]]
    name = by_email["owner@example.com"]["name"]
    assert lines[:4] == [
        f"{name} Added Member to the Dispatch team",
        f"{name} Created the Dispatch team",
        f"{name} Gave Member access to Stock",
        f"{name} Set Member's role to Manager",
    ]
    assert f"{name} Invited late@example.com as Agent" in lines
    joined = await client.get("/v1/audit/events?area=sign-in", headers=owner.headers)
    assert "Accepted an invitation and joined" in [e["what"] for e in joined.json()["events"]]
    # The CSV says the same.
    csv = (await client.get("/v1/audit/export?area=people", headers=owner.headers)).json()["csv"]
    assert "Set Member's role to Manager" in csv
    # The old second list is gone.
    assert (await client.get("/v1/access-log", headers=owner.headers)).status_code == 404

    # Someone who manages members but not settings reads the access areas, and nothing else.
    custom = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "People admin", "permissions": ["members:manage"]},
    )
    assert custom.status_code == 201, custom.text
    keeper = await accept_new(
        client, await invite(client, mailbox, owner, "keeper@example.com", custom.json()["name"])
    )
    assert (await client.get("/v1/audit/events?area=people", headers=keeper)).status_code == 200
    assert (await client.get("/v1/audit/events?area=sign-in", headers=keeper)).status_code == 200
    assert (await client.get("/v1/audit/export?area=people", headers=keeper)).status_code == 200
    assert (await client.get("/v1/audit/events", headers=keeper)).status_code == 403
    assert (await client.get("/v1/audit/events?area=money", headers=keeper)).status_code == 403
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    assert (await client.get("/v1/audit/events?area=people", headers=agent)).status_code == 403


async def test_an_admin_gives_the_roles_she_holds_counting_access_given_on_top(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "shalini@example.com", "admin")
    )
    await accept_new(client, await invite(client, mailbox, owner, "ravi@example.com"))
    members = {
        m["email"]: m["id"] for m in (await client.get("/v1/members", headers=owner.headers)).json()
    }

    async def give() -> tuple[int, int]:
        invited = await client.post(
            "/v1/invitations",
            headers=admin,
            json={"email": "fm@example.com", "role": "finance_manager"},
        )
        changed = await client.patch(
            f"/v1/members/{members['ravi@example.com']}",
            headers=admin,
            json={"role": "finance_manager"},
        )
        return invited.status_code, changed.status_code

    # An Admin does not hold Finance (billing:manage), so the Finance Manager role is not hers.
    assert await give() == (403, 403)
    # Given Finance on top of her role, she holds every permission of it, as her session says.
    given = await client.put(
        f"/v1/members/{members['shalini@example.com']}/workspace-access",
        headers=owner.headers,
        json={"permissions": ["billing:manage"]},
    )
    assert given.status_code == 200, given.text
    assert "billing:manage" in (await client.get("/v1/me", headers=admin)).json()["permissions"]
    assert await give() == (201, 200)
