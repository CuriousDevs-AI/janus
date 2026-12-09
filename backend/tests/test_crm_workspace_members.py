"""CRM Workspaces: people are added from the members directory (by user id), and only active
people of this company can be added, however they are named."""

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def test_people_are_added_by_user_id_from_the_directory(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    other = await signup(client, mailbox, "someone@elsewhere.example")
    made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    assert made.status_code == 201, made.text
    crm = made.json()["id"]

    directory = (await client.get("/v1/members/directory", headers=owner.headers)).json()
    rep = next(p for p in directory if int(p["user_id"]) != owner.user_id)

    added = await client.post(
        f"/v1/crm-workspaces/{crm}/members",
        headers=owner.headers,
        json={"userId": rep["user_id"], "role": "manager"},
    )
    assert added.status_code == 201, added.text
    listed = (await client.get(f"/v1/crm-workspaces/{crm}/members", headers=owner.headers)).json()
    assert [(m["userId"], m["role"]) for m in listed] == [(rep["user_id"], "manager")]

    again = await client.post(
        f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json={"userId": rep["user_id"]}
    )
    assert again.status_code == 409

    # Someone from another company cannot be added, by user id or by membership id.
    async with admin_engine.connect() as db:
        foreign_membership = await db.scalar(
            text("SELECT id FROM memberships WHERE user_id = :u"), {"u": other.user_id}
        )
    for body in ({"userId": str(other.user_id)}, {"membershipId": str(foreign_membership)}):
        refused = await client.post(
            f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json=body
        )
        assert refused.status_code == 422, refused.text
    bad = await client.post(
        f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json={"userId": "abc"}
    )
    assert bad.status_code == 422


async def test_a_crm_with_no_members_counts_everyone_with_crm_access(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """A CRM nobody was added to is open to everyone with CRM access, so it says how many people
    that is instead of "0 members"; once it has members, it counts them."""
    owner = await signup(client, mailbox)
    await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    crms = (await client.get("/v1/crm-workspaces", headers=owner.headers)).json()
    default = next(c for c in crms if c["isDefault"])
    assert (default["memberCount"], default["membersOpen"]) == (2, True)
    one = (await client.get(f"/v1/crm-workspaces/{default['id']}", headers=owner.headers)).json()
    assert (one["memberCount"], one["membersOpen"]) == (2, True)

    directory = (await client.get("/v1/members/directory", headers=owner.headers)).json()
    rep = next(p for p in directory if int(p["user_id"]) != owner.user_id)
    added = await client.post(
        f"/v1/crm-workspaces/{default['id']}/members",
        headers=owner.headers,
        json={"userId": rep["user_id"]},
    )
    assert added.status_code == 201, added.text
    one = (await client.get(f"/v1/crm-workspaces/{default['id']}", headers=owner.headers)).json()
    assert (one["memberCount"], one["membersOpen"]) == (1, False)


async def test_web_forms_are_listed_only_to_people_who_may_use_their_workspace(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rohan = await accept_new(client, await invite(client, mailbox, owner, "rohan@example.com"))
    priya = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    assert made.status_code == 201, made.text
    crm = made.json()["id"]
    rohan_id = (await client.get("/v1/me", headers=rohan)).json()["user"]["id"]
    added = await client.post(
        f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json={"userId": rohan_id}
    )
    assert added.status_code == 201, added.text
    for query, body in (
        (f"?crm_id={crm}", {"name": "Export desk", "slug": "export-desk-form"}),
        ("", {"name": "Contact us", "slug": "contact-us-form"}),
    ):
        form = await client.post(
            f"/v1/web-forms{query}",
            headers=owner.headers,
            json={**body, "notifyEmail": "desk@example.com"},
        )
        assert form.status_code == 201, form.text

    async def names(who: dict[str, str]) -> list[str]:
        listed = await client.get("/v1/web-forms", headers=who)
        assert listed.status_code == 200, listed.text
        return [f["name"] for f in listed.json()]

    assert await names(owner.headers) == ["Contact us", "Export desk"]
    assert await names(rohan) == ["Contact us", "Export desk"]
    assert await names(priya) == ["Contact us"]
    asked = await client.get(f"/v1/web-forms?crm_id={crm}", headers=priya)
    assert asked.status_code == 404
