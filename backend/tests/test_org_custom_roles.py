"""A company's own roles: made from the permissions Janus knows, read-only built-ins, given like any
role, and never a way round the Owner. IT has its own permission, so IT access is not every
business setting."""

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


async def _ids(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, str]:
    members = (await client.get("/v1/members", headers=headers)).json()
    return {m["email"]: m["id"] for m in members}


async def test_custom_role_crud_and_validation(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    other = await signup(client, mailbox, "other@example.com")

    known = await client.get("/v1/roles/permissions", headers=owner.headers)
    assert known.status_code == 200
    assert "it:manage" in known.json()["permissions"]
    assert "portfolio:share" not in known.json()["permissions"]

    made = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "  Accounts   desk ", "permissions": ["billing:manage", "reports:read"]},
    )
    assert made.status_code == 201, made.text
    role = made.json()
    assert role["name"] == "Accounts desk" and role["builtIn"] is False and role["members"] == 0
    assert role["permissions"] == ["billing:manage", "hr:self", "reports:read"]

    listed = (await client.get("/v1/roles", headers=owner.headers)).json()
    assert listed[-1]["name"] == "Accounts desk"
    assert all(item["builtIn"] for item in listed[:-1])
    # Another company never sees it.
    assert "Accounts desk" not in {
        r["name"] for r in (await client.get("/v1/roles", headers=other.headers)).json()
    }

    for bad, status in [
        ({"name": "Spy", "permissions": ["leads:read_all", "root:everything"]}, 422),
        ({"name": "Sharer", "permissions": ["portfolio:share"]}, 422),
        ({"name": "Owner", "permissions": []}, 409),
        ({"name": "company admin", "permissions": []}, 409),
        ({"name": "accounts DESK", "permissions": []}, 409),
        ({"name": "x", "permissions": []}, 422),
    ]:
        response = await client.post("/v1/roles", headers=owner.headers, json=bad)
        assert response.status_code == status, (bad, response.text)

    changed = await client.patch(
        f"/v1/roles/{role['id']}",
        headers=owner.headers,
        json={"name": "Accounts", "permissions": ["billing:manage"]},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["name"] == "Accounts"
    assert changed.json()["permissions"] == ["billing:manage", "hr:self"]

    # Built-in roles are read-only; another company's role is not found.
    admin_id = next(r["id"] for r in listed if r["name"] == "admin")
    assert (
        await client.patch(f"/v1/roles/{admin_id}", headers=owner.headers, json={"name": "Boss"})
    ).status_code == 403
    assert (await client.delete(f"/v1/roles/{admin_id}", headers=owner.headers)).status_code == 403
    assert (
        await client.patch(f"/v1/roles/{role['id']}", headers=other.headers, json={"name": "Mine"})
    ).status_code == 404

    assert (
        await client.delete(f"/v1/roles/{role['id']}", headers=owner.headers)
    ).status_code == 204
    assert "Accounts" not in {
        r["name"] for r in (await client.get("/v1/roles", headers=owner.headers)).json()
    }


async def test_custom_role_is_given_and_works(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    role = (
        await client.post(
            "/v1/roles",
            headers=owner.headers,
            json={"name": "Stock keeper", "permissions": ["stock:adjust", "reports:read"]},
        )
    ).json()
    # Invited straight into the company's own role.
    keeper = await accept_new(
        client, await invite(client, mailbox, owner, "keeper@example.com", "Stock keeper")
    )
    me = (await client.get("/v1/me", headers=keeper)).json()
    assert "stock:adjust" in me["permissions"] and "leads:write" not in me["permissions"]

    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    ids = await _ids(client, owner.headers)
    given = await client.patch(
        f"/v1/members/{ids['agent@example.com']}",
        headers=owner.headers,
        json={"role": "Stock keeper"},
    )
    assert given.status_code == 200 and given.json()["role"] == "Stock keeper"
    assert "stock:adjust" in (await client.get("/v1/me", headers=agent)).json()["permissions"]
    counted = next(
        r
        for r in (await client.get("/v1/roles", headers=owner.headers)).json()
        if r["id"] == role["id"]
    )
    assert counted["members"] == 2

    # A role somebody holds cannot be deleted.
    in_use = await client.delete(f"/v1/roles/{role['id']}", headers=owner.headers)
    assert in_use.status_code == 409 and in_use.json()["error"]["code"] == "role_in_use"

    # A role another company made is not a name this company can give.
    other = await signup(client, mailbox, "other@example.com")
    await client.post(
        "/v1/roles", headers=other.headers, json={"name": "Elsewhere", "permissions": []}
    )
    assert (
        await client.patch(
            f"/v1/members/{ids['agent@example.com']}",
            headers=owner.headers,
            json={"role": "Elsewhere"},
        )
    ).status_code == 422


async def test_me_says_whether_a_role_of_the_company_opens_the_portfolio(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    for name, held, opens in (
        ("Figures", ["portfolio:read", "leads:read_own"], True),
        ("Desk", ["reports:read", "leads:read_own"], False),
    ):
        role = {"name": name, "permissions": held}
        made = await client.post("/v1/roles", headers=owner.headers, json=role)
        assert made.status_code == 201, made.text
        member = await accept_new(
            client, await invite(client, mailbox, owner, f"{name.lower()}@example.com", name)
        )
        [company] = (await client.get("/v1/me", headers=member)).json()["tenants"]
        assert (company["role"], company["portfolio"]) == (name, opens)
        read = await client.get("/v1/portfolio/summary", headers=member)
        assert read.status_code == (200 if opens else 403), name
    [own] = (await client.get("/v1/me", headers=owner.headers)).json()["tenants"]
    assert own["portfolio"] is True


async def test_roles_need_roles_manage_and_never_exceed_the_giver(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    body = {"name": "Helpers", "permissions": ["leads:read_own"]}
    assert (await client.post("/v1/roles", headers=agent, json=body)).status_code == 403
    assert (await client.get("/v1/roles/permissions", headers=agent)).status_code == 403

    # An admin (who has no billing) cannot make or give a role with billing in it.
    wider = {"name": "Money", "permissions": ["billing:manage"]}
    assert (await client.post("/v1/roles", headers=admin, json=wider)).status_code == 403
    assert (await client.post("/v1/roles", headers=admin, json=body)).status_code == 201
    money = await client.post("/v1/roles", headers=owner.headers, json=wider)
    assert money.status_code == 201
    assert (
        await client.patch(f"/v1/roles/{money.json()['id']}", headers=admin, json={"name": "Cash"})
    ).status_code == 403
    ids = await _ids(client, owner.headers)
    assert (
        await client.patch(
            f"/v1/members/{ids['agent@example.com']}", headers=admin, json={"role": "Money"}
        )
    ).status_code == 403
    assert (
        await client.patch(
            f"/v1/members/{ids['agent@example.com']}", headers=admin, json={"role": "Helpers"}
        )
    ).status_code == 200


async def test_last_owner_stays_with_custom_roles(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    everything = (await client.get("/v1/roles/permissions", headers=owner.headers)).json()
    made = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Deputy", "permissions": everything["permissions"]},
    )
    assert made.status_code == 201
    ids = await _ids(client, owner.headers)
    demoted = await client.patch(
        f"/v1/members/{ids[owner.email]}", headers=owner.headers, json={"role": "Deputy"}
    )
    assert demoted.status_code == 409 and demoted.json()["error"]["code"] == "last_owner"

    # A deputy holding every permission a role can hold still cannot touch the Owner.
    deputy = await accept_new(
        client, await invite(client, mailbox, owner, "deputy@example.com", "Deputy")
    )
    assert (
        await client.patch(
            f"/v1/members/{ids[owner.email]}", headers=deputy, json={"status": "disabled"}
        )
    ).status_code == 403
    assert (
        await client.patch(
            f"/v1/members/{ids[owner.email]}", headers=deputy, json={"role": "Deputy"}
        )
    ).status_code == 403


async def test_it_access_is_its_own_permission(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "it@example.com"))
    ids = await _ids(client, owner.headers)
    url = f"/v1/members/{ids['it@example.com']}/workspace-access"
    assert (await client.get("/v1/it/changes", headers=agent)).status_code == 403

    # Business settings are no longer something extra access can give.
    refused = await client.put(
        url, headers=owner.headers, json={"permissions": ["settings:manage"]}
    )
    assert refused.status_code == 422
    given = await client.put(url, headers=owner.headers, json={"permissions": ["it:manage"]})
    assert given.status_code == 200, given.text
    me = (await client.get("/v1/me", headers=agent)).json()
    assert "it:manage" in me["permissions"] and "settings:manage" not in me["permissions"]
    assert (await client.get("/v1/it/changes", headers=agent)).status_code == 200
    # IT does not open business settings or the audit trail.
    assert (await client.get("/v1/audit/events", headers=agent)).status_code == 403
    assert (
        await client.patch("/v1/organization/profile", headers=agent, json={"website": "x.in"})
    ).status_code == 403
    # The Owner holds it with everything else.
    assert "it:manage" in (await client.get("/v1/me", headers=owner.headers)).json()["permissions"]


async def test_seeing_leads_opens_the_crm_and_changing_them_needs_a_way_to_open_them(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "l1"},
        json={"name": "Asha", "phone": "9000022221"},
    )
    deal = (
        await client.post(
            f"/v1/leads/{lead.json()['id']}/deal",
            headers=owner.headers,
            json={"name": "Big", "amount": "75000"},
        )
    ).json()

    alone = await client.post(
        "/v1/roles", headers=owner.headers, json={"name": "Writer", "permissions": ["leads:write"]}
    )
    assert alone.status_code == 422, alone.text
    desk = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Lead Desk", "permissions": ["leads:read_all", "leads:write"]},
    )
    assert desk.status_code == 201, desk.text
    assert "leads:read_own" in desk.json()["permissions"]
    person = await accept_new(
        client, await invite(client, mailbox, owner, "desk@example.com", "Lead Desk")
    )
    for path in ("/v1/leads", f"/v1/deals/{deal['id']}", "/v1/customers"):
        assert (await client.get(path, headers=person)).status_code == 200, path
    changed = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=person,
        json={"name": "Big", "amount": "80000", "version": deal["version"]},
    )
    assert changed.status_code == 200, changed.text

    # A role saved before this rule with only leads:write changes nothing it cannot open, and
    # can be put right.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE roles SET permissions = ARRAY['leads:write'] WHERE id = :r"),
            {"r": int(desk.json()["id"])},
        )
    refused = await client.put(
        f"/v1/deals/{deal['id']}",
        headers=person,
        json={"name": "Big", "amount": "1", "version": changed.json()["version"]},
    )
    assert refused.status_code == 403, refused.text
    mended = await client.patch(
        f"/v1/roles/{desk.json()['id']}",
        headers=owner.headers,
        json={"permissions": ["leads:read_own", "leads:write"]},
    )
    assert mended.status_code == 200, mended.text
