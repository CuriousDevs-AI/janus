import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

STORE = "janus.finance.v1"


async def test_store_round_trip_with_versions(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    empty = await client.get(f"/v1/workspace-state/{STORE}", headers=owner.headers)
    assert empty.status_code == 200
    assert empty.json() == {"store_key": STORE, "version": 0, "data": None}

    first = await client.put(
        f"/v1/workspace-state/{STORE}",
        headers=owner.headers,
        json={"data": {"invoices": [{"number": "INV-1"}]}, "expected_version": 0},
    )
    assert first.status_code == 200, first.text
    assert first.json()["version"] == 1

    second = await client.put(
        f"/v1/workspace-state/{STORE}",
        headers=owner.headers,
        json={"data": {"invoices": []}, "expected_version": 1},
    )
    assert second.status_code == 200, second.text
    assert second.json()["version"] == 2

    latest = await client.get(f"/v1/workspace-state/{STORE}", headers=owner.headers)
    assert latest.json()["data"] == {"invoices": []}


async def test_stale_save_is_refused_and_nothing_is_overwritten(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    await client.put(
        f"/v1/workspace-state/{STORE}",
        headers=owner.headers,
        json={"data": {"n": 1}, "expected_version": 0},
    )
    stale = await client.put(
        f"/v1/workspace-state/{STORE}",
        headers=owner.headers,
        json={"data": {"n": 2}, "expected_version": 0},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "version_conflict"
    latest = await client.get(f"/v1/workspace-state/{STORE}", headers=owner.headers)
    assert latest.json() == {"store_key": STORE, "version": 1, "data": {"n": 1}}


async def test_unknown_store_and_no_session_are_refused(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    unknown = await client.get("/v1/workspace-state/janus.not-a-store", headers=owner.headers)
    assert unknown.status_code == 404
    anonymous = await client.get(f"/v1/workspace-state/{STORE}")
    assert anonymous.status_code == 401


async def test_companies_cannot_see_each_others_stores(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    other = await signup(client, mailbox, "other@example.com")
    await client.put(
        f"/v1/workspace-state/{STORE}",
        headers=owner.headers,
        json={"data": {"secret": "a"}, "expected_version": 0},
    )
    seen = await client.get(f"/v1/workspace-state/{STORE}", headers=other.headers)
    assert seen.json() == {"store_key": STORE, "version": 0, "data": None}


async def test_member_without_the_module_permission_cannot_write(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    # Finance is not an agent's work, so its store is neither readable nor writable to them.
    read = await client.get(f"/v1/workspace-state/{STORE}", headers=agent)
    assert read.status_code == 403
    write = await client.put(
        f"/v1/workspace-state/{STORE}",
        headers=agent,
        json={"data": {"x": 1}, "expected_version": 0},
    )
    assert write.status_code == 403


async def test_manager_can_run_stock_and_projects_but_not_finance(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "manager@example.com", role="manager")
    )
    for key, expected in [
        ("janus.operations.v1", 200),
        ("janus.projects.v1", 200),
        ("janus.finance.v1", 403),
    ]:
        response = await client.put(
            f"/v1/workspace-state/{key}",
            headers=manager,
            json={"data": {"ok": True}, "expected_version": 0},
        )
        assert response.status_code == expected, (key, response.text)


async def test_each_store_is_read_only_by_the_roles_whose_work_uses_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "agent@example.com"))
    manager = await accept_new(
        client, await invite(client, mailbox, owner, "manager@example.com", role="manager")
    )
    expected = {
        # store: (owner, manager, agent)
        "janus.finance.v1": (200, 403, 403),
        "janus.vendors.v1": (200, 200, 403),
        "janus.operations.v1": (200, 200, 403),
        "janus.projects.v1": (200, 200, 403),
        "janus.it.v1": (200, 403, 403),
        "janus.renewals.v1": (200, 200, 403),
        "janus.crm-records.v1": (200, 200, 403),
        "janus.locations.v1": (200, 200, 200),
    }
    for key, codes in expected.items():
        for headers, code in zip((owner.headers, manager, agent), codes, strict=True):
            response = await client.get(f"/v1/workspace-state/{key}", headers=headers)
            assert response.status_code == code, (key, code, response.text)


async def test_a_record_s_documents_are_changed_only_by_who_may_change_the_record(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """Finance people were shown a document on an invoice that only a settings manager could save.
    Now each area saves its own records' documents, and cannot touch another's."""
    owner = await signup(client, mailbox)
    people = {}
    for name, held in (
        ("finance", ["billing:manage"]),
        ("stock", ["stock:adjust"]),
        ("settings", ["settings:manage"]),
    ):
        role = await client.post(
            "/v1/roles", headers=owner.headers, json={"name": f"{name} desk", "permissions": held}
        )
        assert role.status_code == 201, role.text
        invited = await invite(client, mailbox, owner, f"{name}@example.com", f"{name} desk")
        people[name] = await accept_new(client, invited)
    people["owner"] = owner.headers
    url = "/v1/workspace-state/janus.record-documents.v1"

    def doc(kind: str, n: int, link: str = "https://drive.example/a") -> dict[str, str]:
        return {"id": f"doc-{n}", "recordKind": kind, "recordId": "7", "name": "PO", "link": link}

    async def save(who: str, *documents: dict[str, str]) -> int:
        now = (await client.get(url, headers=owner.headers)).json()["version"]
        data = {"state": {"documents": list(documents)}, "version": 1}
        body = {"data": data, "expected_version": now}
        return (await client.put(url, headers=people[who], json=body)).status_code

    invoice, note, dispatch = doc("invoice", 1), doc("credit-note", 2), doc("dispatch", 3)
    assert await save("finance", invoice, note) == 200
    assert await save("stock", dispatch, invoice, note) == 200
    # Another area's document is neither added, changed nor removed, nor moved to one's own.
    assert await save("finance", invoice, note, dispatch, doc("dispatch", 4)) == 403
    assert await save("stock", doc("invoice", 1, "https://evil.example"), note, dispatch) == 403
    assert await save("stock", dispatch, note) == 403
    assert await save("stock", dispatch, note, doc("dispatch", 1)) == 403
    assert await save("finance", invoice, note) == 403
    assert await save("settings", invoice, note, dispatch, doc("invoice", 5)) == 403
    # Nor copied, nor given a document of one's own with its id.
    assert await save("finance", invoice, note, dispatch, dispatch) == 403
    assert await save("finance", invoice, note, dispatch, doc("invoice", 3)) == 422
    # A lead's documents are not kept here (migration 0182), not even the Owner's.
    assert await save("owner", invoice, note, dispatch, doc("lead", 6)) == 403
    kept = (await client.get(url, headers=people["stock"])).json()["data"]["state"]["documents"]
    assert kept == [dispatch, invoice, note]
    # One's own may go, whatever order the rest is in.
    assert await save("finance", note, dispatch) == 200
    assert await save("stock", note) == 200
    assert await save("owner") == 200


async def test_a_page_for_another_company_or_person_is_refused(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    url = f"/v1/workspace-state/{STORE}"
    me = (await client.get("/v1/me", headers=owner.headers)).json()
    first, person = me["tenant"]["id"], me["user"]["id"]
    opened = {"company": first, "person": person}
    body = {"data": {"n": 1}, "expected_version": 0}
    saved = await client.put(url, headers=owner.headers, params=opened, json=body)
    assert saved.status_code == 200, saved.text

    second = await client.post(
        "/v1/portfolio/companies",
        headers=owner.headers,
        json={"name": "Pune Retail", "industry": "Retail"},
    )
    moved = await client.post(
        "/v1/me/switch-tenant", headers=owner.headers, json={"tenant_id": int(second.json()["id"])}
    )
    headers = {"Authorization": f"Bearer {moved.json()['access_token']}"}
    # The first company's page, still open: neither saved in the second company nor shown its copy.
    late = await client.put(url, headers=headers, params=opened, json=body)
    assert (late.status_code, late.json()["error"]["code"]) == (409, "session_moved")
    assert (await client.get(url, headers=headers, params=opened)).status_code == 409
    other_person = {"company": second.json()["id"], "person": "999999"}
    assert (
        await client.put(url, headers=headers, params=other_person, json=body)
    ).status_code == 409
    assert (await client.get(url, headers=headers)).json()["version"] == 0

    # A page from before pages said whose they are still saves.
    assert (await client.put(url, headers=headers, json=body)).status_code == 200
