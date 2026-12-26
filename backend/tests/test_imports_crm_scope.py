"""Imports follow the CRM workspaces a person may use, by the same check as sources
(T-crm-sales-192): elsewhere they cannot start one, move one there, or find one."""

import json
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.core.security import cipher
from tests.conftest import Mailbox
from tests.helpers import Account, signup
from tests.test_data_imports import count, drain
from tests.test_data_imports import uploads as uploads
from tests.test_data_imports import worker as worker
from tests.test_plugins import _desk, crms

Headers = dict[str, str]
NOT_YOURS = "You don't work in that CRM workspace."


async def _upload(client: httpx.AsyncClient, who: Headers, crm: str | None) -> httpx.Response:
    return await client.post(
        "/v1/imports",
        params={"fileName": "leads.csv", **({"crmId": crm} if crm else {})},
        content=b"Name,Phone\nAsha,9876500001\n",
        headers={**who, "Content-Type": "text/csv"},
    )


def _refused(response: httpx.Response, message: str = NOT_YOURS) -> None:
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_crm" and error["message"].startswith(message), error


async def _close_sales(client: httpx.AsyncClient, owner: Account, sales: str) -> None:
    """Gives the default workspace a member (the owner), so nobody else limited is in it."""
    me = (await client.get("/v1/me", headers=owner.headers)).json()["user"]["id"]
    added = await client.post(
        f"/v1/crm-workspaces/{sales}/members", headers=owner.headers, json={"userId": me}
    )
    assert added.status_code == 201, added.text


async def test_an_import_goes_only_into_a_workspace_the_person_may_use(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    rohan, desk = await _desk(client, mailbox, owner, exports)

    # A file: refused in Exports, in the same words as a workspace that does not exist.
    _refused(await _upload(client, desk, exports))
    _refused(await _upload(client, desk, str(int(exports) + 100_000)))
    assert await count(admin_engine, "SELECT count(*) FROM data_imports") == 0
    for who, crm, into in [
        (desk, sales, sales),
        (desk, None, sales),
        (rohan, exports, exports),
        (owner.headers, exports, exports),
        (owner.headers, None, sales),
    ]:
        made = await _upload(client, who, crm)
        assert made.status_code == 201 and made.json()["crmId"] == into, made.text

    # Moving their own import there.
    mine = (await _upload(client, desk, sales)).json()["id"]
    await drain(worker)
    _refused(await client.put(f"/v1/imports/{mine}", headers=desk, json={"crmId": int(exports)}))
    kept = (await client.get(f"/v1/imports/{mine}", headers=desk)).json()
    assert (kept["crmId"], kept["status"]) == (sales, "mapping")
    moved = await client.put(
        f"/v1/imports/{mine}", headers=owner.headers, json={"crmId": int(exports)}
    )
    assert moved.status_code == 200 and moved.json()["crmId"] == exports, moved.text

    # Someone who is not in the default workspace has to choose theirs.
    await _close_sales(client, owner, sales)
    _refused(await _upload(client, rohan, None), "This would go to the default CRM")
    assert (await _upload(client, rohan, exports)).status_code == 201
    assert (await _upload(client, owner.headers, None)).json()["crmId"] == sales


async def test_a_pull_from_another_crm_goes_only_into_a_workspace_the_person_may_use(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    rohan, desk = await _desk(client, mailbox, owner, exports)
    secret = cipher().encrypt(json.dumps({"access_key": "a", "secret_key": "b"}).encode())
    async with admin_engine.begin() as db:
        account = await db.scalar(
            text(
                "INSERT INTO plugin_connections"
                " (tenant_id, plugin, label, status, credentials_encrypted, config)"
                " SELECT tenant_id, 'leadsquared', 'Old CRM', 'connected', :secret, '{}'"
                " FROM crm_workspaces WHERE id = :sales RETURNING id"
            ),
            {"secret": secret.decode(), "sales": int(sales)},
        )

    async def fetch(who: Headers, crm: str | None) -> httpx.Response:
        body: dict[str, Any] = {"objects": ["leads"], "crmId": int(crm) if crm else None}
        path = f"/v1/imports/connections/{account}/fetch"
        return await client.post(path, headers=who, json=body)

    _refused(await fetch(desk, exports))
    await _close_sales(client, owner, sales)
    _refused(await fetch(rohan, None), "This would go to the default CRM")
    made = await fetch(rohan, exports)
    assert made.status_code == 201 and made.json()["crmId"] == exports, made.text
    ended = await client.post(f"/v1/imports/{made.json()['id']}/cancel", headers=rohan)
    assert ended.status_code == 200, ended.text
    owners = await fetch(owner.headers, None)
    assert owners.status_code == 201 and owners.json()["crmId"] == sales, owners.text


async def test_an_import_into_another_workspace_is_not_found(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    uploads: Path,
) -> None:
    owner = await signup(client, mailbox)
    sales, exports = await crms(client, owner)
    rohan, desk = await _desk(client, mailbox, owner, exports)
    theirs = (await _upload(client, owner.headers, exports)).json()["id"]
    shared = (await _upload(client, owner.headers, sales)).json()["id"]
    await drain(worker)

    async def listed(who: Headers) -> set[str]:
        return {i["id"] for i in (await client.get("/v1/imports", headers=who)).json()}

    assert await listed(desk) == {shared}
    assert await listed(rohan) == await listed(owner.headers) == {theirs, shared}

    async def closed_to_desk() -> None:
        for method, action in [
            ("GET", ""),
            ("PUT", ""),
            ("GET", "/issues"),
            ("GET", "/errors"),
            ("POST", "/start"),
            ("POST", "/cancel"),
            ("POST", "/undo"),
        ]:
            body = {"crmId": int(sales)} if method == "PUT" else None
            response = await client.request(
                method, f"/v1/imports/{theirs}{action}", headers=desk, json=body
            )
            assert response.status_code == 404, (method, action, response.text)

    await closed_to_desk()
    # Rohan, in Exports, runs it; the owner undoes it.
    saved = await client.put(f"/v1/imports/{theirs}", headers=rohan, json={})
    assert saved.status_code == 200, saved.text
    await drain(worker)
    started = await client.post(f"/v1/imports/{theirs}/start", headers=rohan)
    assert started.status_code == 200, started.text
    await drain(worker)
    await closed_to_desk()
    for path in ("", "/issues", "/errors"):
        seen = await client.get(f"/v1/imports/{theirs}{path}", headers=rohan)
        assert seen.status_code == 200, seen.text
    undone = await client.post(f"/v1/imports/{theirs}/undo", headers=owner.headers)
    assert undone.status_code == 200, undone.text
