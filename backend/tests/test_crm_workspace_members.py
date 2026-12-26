"""CRM Workspaces: people are added from the members directory (by user id), and only active
people of this company can be added, however they are named."""

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_calendar_booking import ALL_WEEK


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


async def test_a_web_form_is_read_and_changed_by_id_only_by_people_who_may_use_its_workspace(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    desk = ["sources:manage", "leads:read_own", "leads:write"]
    role = await client.post(
        "/v1/roles", headers=owner.headers, json={"name": "Lead desk", "permissions": desk}
    )
    assert role.status_code == 201, role.text
    # Same role; only Rohan is a member of the Exports workspace.
    rohan = await accept_new(
        client, await invite(client, mailbox, owner, "rohan@example.com", "Lead desk")
    )
    desk = await accept_new(
        client, await invite(client, mailbox, owner, "desk@example.com", "Lead desk")
    )
    assert "leads:read_all" not in (await client.get("/v1/me", headers=desk)).json()["permissions"]
    made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    crm = made.json()["id"]
    rohan_id = (await client.get("/v1/me", headers=rohan)).json()["user"]["id"]
    added = await client.post(
        f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json={"userId": rohan_id}
    )
    assert added.status_code == 201, added.text
    ids = {}
    for query, name, slug in (
        (f"?crm_id={crm}", "Export desk", "export-desk-form"),
        ("", "Contact us", "contact-us-form"),
    ):
        form = await client.post(
            f"/v1/web-forms{query}", headers=owner.headers, json={"name": name, "slug": slug}
        )
        assert form.status_code == 201, form.text
        ids[name] = form.json()["id"]
    exports, contact = ids["Export desk"], ids["Contact us"]

    # Outside its workspace a form is not found by id either, and nothing about it changes.
    assert (await client.get(f"/v1/web-forms/{exports}/embed", headers=desk)).status_code == 404
    renamed = await client.patch(
        f"/v1/web-forms/{exports}", headers=desk, json={"name": "Renamed", "active": False}
    )
    assert renamed.status_code == 404
    assert (await client.delete(f"/v1/web-forms/{exports}", headers=desk)).status_code == 404
    listed = (await client.get(f"/v1/web-forms?crm_id={crm}", headers=owner.headers)).json()
    assert [(f["name"], f["active"]) for f in listed] == [("Export desk", True)]

    # A form with no workspace belongs to the default one, which the desk may use.
    embed = await client.get(f"/v1/web-forms/{contact}/embed", headers=desk)
    assert embed.status_code == 200 and "contact-us-form" in embed.json()["html"]
    edited = await client.patch(f"/v1/web-forms/{contact}", headers=desk, json={"name": "Contact"})
    assert edited.status_code == 200 and edited.json()["name"] == "Contact"

    # A member of the workspace and the Owner still embed, edit and delete it.
    embed = await client.get(f"/v1/web-forms/{exports}/embed", headers=rohan)
    assert embed.status_code == 200 and "export-desk-form" in embed.json()["html"]
    edited = await client.patch(f"/v1/web-forms/{exports}", headers=rohan, json={"name": "Exports"})
    assert edited.status_code == 200 and edited.json()["name"] == "Exports"
    deleted = await client.delete(f"/v1/web-forms/{exports}", headers=owner.headers)
    assert deleted.status_code == 204
    again = await client.delete(f"/v1/web-forms/{exports}", headers=owner.headers)
    assert again.status_code == 404
    assert (await client.get(f"/v1/web-forms?crm_id={crm}", headers=owner.headers)).json() == []


async def test_records_are_filed_only_in_a_workspace_of_ones_own_company_one_may_use(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    a = await signup(client, mailbox, "a@example.com")
    b = await signup(client, mailbox, "b@example.com")

    async def default_crm(who: dict[str, str]) -> str:
        spaces = (await client.get("/v1/crm-workspaces", headers=who)).json()
        return str(next(x["id"] for x in spaces if x["isDefault"]))

    async def file_in(who: dict[str, str], crm: str, n: int) -> list[httpx.Response]:
        return [
            await client.post(
                f"/v1/leads?crm_id={crm}",
                headers={**who, "Idempotency-Key": f"l{n}"},
                json={"name": f"Lead {n}", "phone": f"900001{n:04d}"},
            ),
            await client.post(
                "/v1/activities", headers=who, json={"kind": "task", "subject": "x", "crmId": crm}
            ),
            await client.post(
                "/v1/booking-pages",
                headers=who,
                json={"title": "Demo", "durations": [30], "workingHours": ALL_WEEK, "crmId": crm},
            ),
            await client.post(
                f"/v1/web-forms?crm_id={crm}", headers=who, json={"name": "F", "slug": f"qa-f-{n}"}
            ),
        ]

    a_crm = await default_crm(a.headers)
    for refused in await file_in(b.headers, a_crm, 1):
        assert refused.status_code == 404, refused.text
        assert refused.json()["error"]["message"] == "CRM workspace not found."
    for made in await file_in(b.headers, await default_crm(b.headers), 2):
        assert made.status_code == 201, made.text
    # The database refuses the link too, whatever path writes it.
    with pytest.raises(IntegrityError):
        async with admin_engine.begin() as db:
            await db.execute(text("UPDATE leads SET crm_id = :c"), {"c": int(a_crm)})

    a_team = (await client.post("/v1/teams", headers=a.headers, json={"name": "A"})).json()["id"]
    async with admin_engine.connect() as db:
        a_member = await db.scalar(
            text("SELECT id FROM memberships WHERE user_id = :u"), {"u": a.user_id}
        )
        b_member = await db.scalar(
            text("SELECT id FROM memberships WHERE user_id = :u"), {"u": b.user_id}
        )
    for body in ({"lead_id": str(a_member)}, {"parent_id": str(a_team)}):
        refused = await client.post("/v1/teams", headers=b.headers, json={"name": "B", **body})
        assert refused.status_code == 422, refused.text
    made = await client.post(
        "/v1/teams", headers=b.headers, json={"name": "B", "lead_id": b_member}
    )
    assert made.status_code == 201, made.text
    moved = await client.patch(
        f"/v1/teams/{made.json()['id']}", headers=b.headers, json={"parent_id": a_team}
    )
    assert moved.status_code == 422, moved.text

    # Within a company: a rep outside a workspace that has members files nothing in it.
    rep = await accept_new(client, await invite(client, mailbox, b, "rep@example.com"))
    exports = (
        await client.post("/v1/crm-workspaces", headers=b.headers, json={"name": "Exports"})
    ).json()["id"]
    member = await accept_new(client, await invite(client, mailbox, b, "rep2@example.com"))
    member_id = (await client.get("/v1/me", headers=member)).json()["user"]["id"]
    await client.post(
        f"/v1/crm-workspaces/{exports}/members", headers=b.headers, json={"userId": member_id}
    )
    for refused in (await file_in(rep, str(exports), 3))[:2]:
        assert refused.status_code == 404, refused.text
        assert refused.json()["error"]["message"] == "CRM workspace not found."
    async with admin_engine.connect() as db:
        filed = await db.scalar(
            text(
                "SELECT (SELECT count(*) FROM leads WHERE crm_id = :c)"
                " + (SELECT count(*) FROM crm_activities WHERE crm_id = :c)"
            ),
            {"c": int(exports)},
        )
    assert filed == 0


async def test_only_people_in_a_leads_workspace_turn_it_into_a_deal(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    member = await accept_new(client, await invite(client, mailbox, owner, "rep2@example.com"))
    rep_id = (await client.get("/v1/me", headers=rep)).json()["user"]["id"]
    member_id = (await client.get("/v1/me", headers=member)).json()["user"]["id"]
    exports = (
        await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    ).json()["id"]
    await client.post(
        f"/v1/crm-workspaces/{exports}/members", headers=owner.headers, json={"userId": member_id}
    )

    async def lead_for(who: str, key: str, phone: str) -> str:
        made = await client.post(
            f"/v1/leads?crm_id={exports}",
            headers={**owner.headers, "Idempotency-Key": key},
            json={"name": f"Lead {key}", "phone": phone},
        )
        assert made.status_code == 201, made.text
        given = await client.post(
            "/v1/leads/assign",
            headers=owner.headers,
            json={"leadIds": [made.json()["id"]], "ownerId": who},
        )
        assert given.status_code == 200, given.text
        return str(made.json()["id"])

    # A rep given a lead in a workspace he is not in neither makes nor gets back its deal.
    outside = await lead_for(str(rep_id), "x1", "9000011114")
    for body in ({"name": "Hidden", "amount": "12345"}, {"name": "Again", "amount": "1"}):
        refused = await client.post(f"/v1/leads/{outside}/deal", headers=rep, json=body)
        assert refused.status_code == 404, refused.text
        assert refused.json()["error"]["message"] == "Lead not found."
    made = await client.post(
        f"/v1/leads/{outside}/deal", headers=owner.headers, json={"name": "Big", "amount": "500"}
    )
    assert made.status_code == 200, made.text
    again = await client.post(
        f"/v1/leads/{outside}/deal", headers=owner.headers, json={"name": "Big", "amount": "9"}
    )
    assert again.json()["id"] == made.json()["id"] and again.json()["amount"] == "500.00"

    # A member converts her own lead there, once.
    inside = await lead_for(str(member_id), "x2", "9000011115")
    first = await client.post(
        f"/v1/leads/{inside}/deal", headers=member, json={"name": "Ok", "amount": "10"}
    )
    assert first.status_code == 200, first.text
    second = await client.post(
        f"/v1/leads/{inside}/deal", headers=member, json={"name": "Ok", "amount": "20"}
    )
    assert second.status_code == 200 and second.json()["id"] == first.json()["id"]


async def test_a_web_form_follows_where_its_switch_now_feeds(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """Form access follows the form's switch in Lead Sources, not where it was first made, with
    the plugins API's answers: outside it not found, shared with such a workspace not changed."""
    owner = await signup(client, mailbox)
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Lead desk", "permissions": ["sources:manage", "leads:read_own"]},
    )
    assert role.status_code == 201, role.text
    desk = await accept_new(
        client, await invite(client, mailbox, owner, "desk@example.com", "Lead desk")
    )
    rohan = await accept_new(
        client, await invite(client, mailbox, owner, "rohan@example.com", "Lead desk")
    )
    spaces = (await client.get("/v1/crm-workspaces", headers=owner.headers)).json()
    sales = next(c["id"] for c in spaces if c["isDefault"])
    crm = (
        await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    ).json()["id"]
    rohan_id = (await client.get("/v1/me", headers=rohan)).json()["user"]["id"]
    added = await client.post(
        f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json={"userId": rohan_id}
    )
    assert added.status_code == 201, added.text
    ids = {}
    for query, name in (("", "Moved out"), (f"?crm_id={crm}", "Moved in")):
        form = await client.post(
            f"/v1/web-forms{query}",
            headers=owner.headers,
            json={"name": name, "slug": name.lower().replace(" ", "-")},
        )
        assert form.status_code == 201, form.text
        ids[name] = form.json()["id"]
    routes = {
        r["connectionLabel"]: r
        for r in (await client.get("/v1/plugins/routes", headers=owner.headers)).json()
    }

    async def move(name: str, to: str) -> None:
        moved = await client.patch(
            f"/v1/plugins/routes/{routes[f'Web form: {name}']['id']}",
            headers=owner.headers,
            json={"crmId": int(to)},
        )
        assert moved.status_code == 200, moved.text

    await move("Moved out", crm)
    await move("Moved in", sales)
    out, into = ids["Moved out"], ids["Moved in"]

    # Moved to Exports: the desk no longer finds it, lists it or changes it.
    for method, path, body in [
        ("GET", f"/v1/web-forms/{out}/embed", None),
        ("PATCH", f"/v1/web-forms/{out}", {"active": False}),
        ("DELETE", f"/v1/web-forms/{out}", None),
    ]:
        refused = await client.request(method, path, headers=desk, json=body)
        assert refused.status_code == 404, (method, path, refused.text)
    listed = (await client.get("/v1/web-forms", headers=desk)).json()
    assert [f["name"] for f in listed] == ["Moved in"]
    sales_forms = (await client.get(f"/v1/web-forms?crm_id={sales}", headers=owner.headers)).json()
    assert [f["name"] for f in sales_forms] == ["Moved in"]

    # Moved to Sales: the Sales people it now feeds use it.
    embed = await client.get(f"/v1/web-forms/{into}/embed", headers=desk)
    assert embed.status_code == 200, embed.text
    renamed = await client.patch(f"/v1/web-forms/{into}", headers=desk, json={"name": "Ours"})
    assert renamed.status_code == 200, renamed.text

    # Switched on in Exports as well: read, but changed only by someone in both.
    also = await client.post(
        "/v1/plugins/routes",
        headers=owner.headers,
        json={"connectionId": int(routes["Web form: Moved in"]["connectionId"]), "crmId": int(crm)},
    )
    assert also.status_code == 201, also.text
    assert (await client.get(f"/v1/web-forms/{into}/embed", headers=desk)).status_code == 200
    for method, body in (("PATCH", {"name": "Mine"}), ("DELETE", None)):
        refused = await client.request(method, f"/v1/web-forms/{into}", headers=desk, json=body)
        assert refused.status_code == 403, (method, refused.text)
        assert refused.json()["error"]["code"] == "shared_connection"
    edited = await client.patch(f"/v1/web-forms/{out}", headers=rohan, json={"name": "Exports"})
    assert edited.status_code == 200, edited.text
    gone = await client.delete(f"/v1/web-forms/{into}", headers=rohan)
    assert gone.status_code == 204, gone.text


async def test_who_is_in_a_workspace_is_shown_only_to_people_who_may_open_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rohan = await accept_new(client, await invite(client, mailbox, owner, "rohan@example.com"))
    priya = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    crm = f"/v1/crm-workspaces/{made.json()['id']}"
    # Open to everyone with CRM access until it has members.
    assert (await client.get(f"{crm}/members", headers=priya)).json() == []
    rohan_id = (await client.get("/v1/me", headers=rohan)).json()["user"]["id"]
    added = await client.post(f"{crm}/members", headers=owner.headers, json={"userId": rohan_id})
    assert added.status_code == 201, added.text
    member = f"{crm}/members/{added.json()['id']}"

    for path in (crm, f"{crm}/members"):
        refused = await client.get(path, headers=priya)
        assert refused.status_code == 404, (path, refused.text)
        assert refused.json()["error"]["message"] == "CRM workspace not found."
    # Changing a workspace is for admins: an agent, in it or not, may not.
    for who in (priya, rohan):
        for method, path, body in (
            ("PATCH", crm, {"name": "Mine"}),
            ("POST", f"{crm}/archive", None),
            ("POST", f"{crm}/members", {"userId": rohan_id}),
            ("PATCH", member, {"role": "manager"}),
            ("DELETE", member, None),
        ):
            denied = await client.request(method, path, headers=who, json=body)
            assert denied.status_code == 403, (method, path, denied.text)
    # Someone in it sees who else is; an owner or admin manages it without being added.
    for who in (rohan, owner.headers, admin):
        listed = await client.get(f"{crm}/members", headers=who)
        assert [m["userId"] for m in listed.json()] == [rohan_id], listed.text
    changed = await client.patch(member, headers=admin, json={"role": "manager"})
    assert changed.status_code == 200 and changed.json()["role"] == "manager", changed.text
    assert (await client.delete(member, headers=admin)).status_code == 204


async def test_adding_a_lead_or_customer_says_when_the_person_is_in_no_workspace(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """The lead went to the default workspace, which its adder could not open, and they were told
    "Lead not found."."""
    owner = await signup(client, mailbox)
    rohan = await accept_new(client, await invite(client, mailbox, owner, "rohan@example.com"))
    priya = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    count = 0

    async def add(kind: str, who: dict[str, str]) -> httpx.Response:
        nonlocal count
        count += 1
        return await client.post(
            f"/v1/{kind}",
            headers={**who, "Idempotency-Key": f"add-{count}"},
            json={"name": f"Meena Rao {count}", "phone": f"98765002{count:02d}"},
        )

    async def workspace(name: str) -> str:
        made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": name})
        assert made.status_code == 201, made.text
        return str(made.json()["id"])

    async def join(crm: str, who: dict[str, str]) -> None:
        person = (await client.get("/v1/me", headers=who)).json()["user"]["id"]
        added = await client.post(
            f"/v1/crm-workspaces/{crm}/members", headers=owner.headers, json={"userId": person}
        )
        assert added.status_code == 201, added.text

    # A workspace without members is open: even the company's first lead may be an agent's.
    assert (await add("leads", priya)).status_code == 201
    crms = (await client.get("/v1/crm-workspaces", headers=owner.headers)).json()
    await join(next(c["id"] for c in crms if c["isDefault"]), rohan)
    for kind in ("leads", "customers"):
        refused = await add(kind, priya)
        assert refused.status_code == 403, refused.text
        assert refused.json()["error"]["message"] == (
            "You are not in any CRM workspace yet, so there is nowhere to add this. Ask your"
            " company's Owner or an admin to add you to one."
        )
        assert (await add(kind, rohan)).status_code == 201
        assert (await add(kind, owner.headers)).status_code == 201
    assert (await client.get("/v1/leads", headers=owner.headers)).headers["x-total-count"] == "5"

    # In one workspace that is not the default: it goes there. In two: they choose.
    exports = await workspace("Exports")
    await join(exports, priya)
    lead = await add("leads", priya)
    assert lead.status_code == 201 and lead.json()["crmId"] == exports, lead.text
    assert (await add("customers", priya)).status_code == 201
    await join(await workspace("Retail"), priya)
    for kind in ("leads", "customers"):
        asked = await add(kind, priya)
        assert asked.status_code == 422, asked.text
        assert asked.json()["error"]["message"] == "Choose which CRM workspace this goes into."
