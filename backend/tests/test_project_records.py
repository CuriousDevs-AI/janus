import httpx

from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

BODY = {
    "external_key": "prj-100",
    "name": "Jaipur dock layout",
    "client": "Internal",
    "status": "active",
    "budget": "78000.00",
    "start_on": "2026-10-10",
    "end_on": "2026-11-20",
}


async def test_create_list_and_close_a_project(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    created = await client.post("/v1/project-records", headers=owner.headers, json=BODY)
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "active"

    listed = await client.get("/v1/project-records", headers=owner.headers)
    assert [p["external_key"] for p in listed.json()] == ["prj-100"]

    duplicate = await client.post("/v1/project-records", headers=owner.headers, json=BODY)
    assert duplicate.status_code == 409

    done = await client.post(
        "/v1/project-records/prj-100/close", headers=owner.headers, json={"cost": "0"}
    )
    assert done.status_code == 200 and done.json()["status"] == "done"
    reopened = await client.patch(
        "/v1/project-records/prj-100", headers=owner.headers, json={"status": "active"}
    )
    assert reopened.status_code == 409
    assert reopened.json()["error"]["code"] == "closed"


async def test_rules_on_dates_status_and_owner(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    backwards = {**BODY, "external_key": "prj-101", "end_on": "2026-09-01"}
    assert (
        await client.post("/v1/project-records", headers=owner.headers, json=backwards)
    ).status_code == 422
    bad_status = {**BODY, "external_key": "prj-102", "status": "maybe"}
    assert (
        await client.post("/v1/project-records", headers=owner.headers, json=bad_status)
    ).status_code == 422
    stranger = await signup(client, mailbox, "stranger@example.com")
    foreign_owner = {**BODY, "external_key": "prj-103", "owner_user_id": str(stranger.user_id)}
    refused = await client.post("/v1/project-records", headers=owner.headers, json=foreign_owner)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "owner_not_in_company"


async def test_members_without_project_rights_are_refused_and_companies_are_isolated(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    await client.post("/v1/project-records", headers=owner.headers, json=BODY)
    assert (await client.get("/v1/project-records", headers=agent)).status_code == 403
    assert (
        await client.post("/v1/project-records", headers=agent, json={**BODY, "external_key": "x"})
    ).status_code == 403
    other = await signup(client, mailbox, "other@example.com")
    assert (await client.get("/v1/project-records", headers=other.headers)).json() == []
    assert (
        await client.patch(
            "/v1/project-records/prj-100", headers=other.headers, json={"status": "done"}
        )
    ).status_code == 404


STORE = "/v1/workspace-state/janus.projects.v1"


async def _customer(client: httpx.AsyncClient, owner: Account, phone: str, state: str) -> str:
    """A customer of this company, kept in `state`."""
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": f"lead-{phone}"},
        json={"name": f"Buyer {phone}", "phone": phone},
    )
    assert lead.status_code in (200, 201), lead.text
    contact = str(lead.json()["customerId"])
    placed = await client.patch(
        f"/v1/contacts/{contact}", headers=owner.headers, json={"placeOfSupply": state}
    )
    assert placed.status_code == 200, placed.text
    return contact


async def _link(client: httpx.AsyncClient, headers: dict[str, str], **links: str) -> dict[str, str]:
    """Saves the Projects store with these projects' links; the links it then holds."""
    held = (await client.get(STORE, headers=headers)).json()
    projects = [{"id": key, "name": key, "customerId": to} for key, to in links.items()]
    saved = await client.put(
        STORE,
        headers=headers,
        json={
            "data": {"version": 0, "state": {"projects": projects}},
            "expected_version": held["version"],
        },
    )
    assert saved.status_code == 200, saved.text
    rows = saved.json()["data"]["state"]["projects"]
    return {row["id"]: row["customerId"] for row in rows if "customerId" in row}


async def _member(
    client: httpx.AsyncClient, mailbox: Mailbox, owner: Account, name: str, *permissions: str
) -> tuple[dict[str, str], str]:
    """Someone with a role of just these permissions, and that role's id."""
    role = await client.post(
        "/v1/roles", headers=owner.headers, json={"name": name, "permissions": list(permissions)}
    )
    assert role.status_code == 201, role.text
    token = await invite(client, mailbox, owner, f"{name.lower()}@example.com", name)
    return await accept_new(client, token), str(role.json()["id"])


# Nobody to bill: no link, a customer that is gone, or no such project.
NOBODY = {"customerState": None, "customer": None, "customerCompany": None}


async def _state(client: httpx.AsyncClient, headers: dict[str, str], key: str) -> object:
    answer = await client.get(f"/v1/project-records/{key}/customer-state", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def test_whoever_bills_a_project_gets_only_the_state_of_its_customer(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    customer = await _customer(client, owner, "9000003101", "Karnataka")
    assert await _link(client, owner.headers, linked=customer) == {"linked": customer}
    biller, role = await _member(
        client, mailbox, owner, "Biller", "projects:manage", "billing:manage"
    )
    assert (await client.get(f"/v1/contacts/{customer}", headers=biller)).status_code == 403

    assert await _state(client, biller, "linked") == {
        "customerState": "Karnataka",
        "customer": "Buyer 9000003101",
        "customerCompany": "",
    }
    # A project without a link, and none at all, read the same.
    assert await _state(client, biller, "nothing") == NOBODY
    # The bill's tax depends on it, so it is given with Address hidden, as for won deals.
    hidden = await client.put(
        f"/v1/field-access/{role}", headers=owner.headers, json={"fields": {"address": "hidden"}}
    )
    assert hidden.status_code == 200, hidden.text
    assert await _state(client, biller, "linked") == {
        "customerState": "Karnataka",
        "customer": "Buyer 9000003101",
        "customerCompany": "",
    }

    for name, permission in (("Planner", "projects:manage"), ("Clerk", "billing:manage")):
        one, _ = await _member(client, mailbox, owner, name, permission)
        refused = await client.get("/v1/project-records/linked/customer-state", headers=one)
        assert refused.status_code == 403
    other = await signup(client, mailbox, "other@example.com")
    assert await _state(client, other.headers, "linked") == NOBODY


async def test_a_project_link_is_no_way_to_ask_about_any_customer(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    first = await _customer(client, owner, "9000003201", "Karnataka")
    second = await _customer(client, owner, "9000003202", "Kerala")
    await _link(client, owner.headers, a=first)
    biller, _ = await _member(client, mailbox, owner, "Biller", "projects:manage", "billing:manage")
    seller, _ = await _member(
        client, mailbox, owner, "Seller", "projects:manage", "billing:manage", "leads:read_own"
    )
    mine = await client.get(f"/v1/contacts/{second}", headers=seller)
    assert mine.status_code == 404
    for headers in (biller, seller):
        # The link the Owner made stays; new ones to customers they cannot open are not taken.
        assert await _link(client, headers, a=first, b=second, c=first) == {"a": first}
        assert await _state(client, headers, "b") == NOBODY
        assert await _link(client, headers, a=second) == {}
        await _link(client, owner.headers, a=first)

    # Another company's customer is no customer here, not even for its Owner.
    other = await signup(client, mailbox, "other@example.com")
    assert await _link(client, other.headers, a=first) == {}
    assert await _state(client, other.headers, "a") == NOBODY
