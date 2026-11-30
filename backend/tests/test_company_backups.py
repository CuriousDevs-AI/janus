"""Company backups, restores and the sandbox: made by the worker under its restricted login,
stored encrypted, restored into a new company with every link translated, Owner only, one
company never sees another's, and a sandbox never sends."""

import io
import os
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.backup import crypto, jobs
from janus_api.backup.sandbox import NOT_SENT
from janus_api.business import webhooks
from janus_api.core import blobstore
from janus_api.core.errors import ApiError
from tests.conftest import Mailbox
from tests.helpers import PASSWORD, Account, accept_new, invite, signup
from tests.test_workflow_crm import _drain, _flow, _runs, _step

PUBLIC = "93.184.216.34"


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture(autouse=True)
def uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    return tmp_path


async def _one(admin_engine: AsyncEngine, statement: str, **values: Any) -> Any:
    async with admin_engine.connect() as connection:
        return await connection.scalar(text(statement), values)


async def _rows(admin_engine: AsyncEngine, statement: str, **values: Any) -> list[Any]:
    async with admin_engine.connect() as connection:
        return list((await connection.execute(text(statement), values)).all())


async def _seed(client: httpx.AsyncClient, owner: Account) -> None:
    for key, name in (("b-1", "Meera Traders"), ("b-2", "Kaveri Textiles")):
        lead = await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": key},
            json={"name": name, "phone": f"98765{abs(hash(key)) % 10**5:05d}"},
        )
        assert lead.status_code in (200, 201), lead.text
        if key == "b-1":
            lead_id = lead.json()["id"]
            note = await client.post(
                f"/v1/leads/{lead_id}/notes",
                headers=owner.headers,
                json={"body": "Wants 200 metres by Diwali"},
            )
            assert note.status_code in (200, 201), note.text
            deal = await client.post(
                f"/v1/leads/{lead_id}/deal",
                headers=owner.headers,
                json={"name": "Diwali order", "amount": "75000", "stage": "new"},
            )
            assert deal.status_code == 200, deal.text


async def _backup(
    client: httpx.AsyncClient, owner: Account, worker: async_sessionmaker[AsyncSession]
) -> dict[str, Any]:
    started = await client.post("/v1/business/backups", headers=owner.headers)
    assert started.status_code == 202, started.text
    busy = await client.post("/v1/business/backups", headers=owner.headers)
    assert busy.status_code == 409
    assert await jobs.backup_once(worker, wait=True)
    listed = await client.get("/v1/business/backups", headers=owner.headers)
    assert listed.status_code == 200, listed.text
    backup = listed.json()["backups"][0]
    assert backup["status"] == "ready", backup
    return dict(backup)


RELATIONS = """
SELECT c.name, d.name, d.amount,
       (SELECT count(*) FROM crm_activities a WHERE a.lead_id = l.id AND a.tenant_id = l.tenant_id)
  FROM deals d
  JOIN leads l ON l.id = d.lead_id AND l.tenant_id = d.tenant_id
  JOIN contacts c ON c.id = l.contact_id AND c.tenant_id = l.tenant_id
 WHERE d.tenant_id = :tenant
"""
COUNTED = (
    "leads",
    "contacts",
    "deals",
    "lead_notes",
    "crm_activities",
    "crm_workspaces",
    "ingest_receipts",
)


async def _counts(admin_engine: AsyncEngine, tenant: int) -> dict[str, int]:
    return {
        table: int(
            await _one(admin_engine, f"SELECT count(*) FROM {table} WHERE tenant_id = :t", t=tenant)
        )
        for table in COUNTED
    }


async def test_backup_then_restore_into_a_new_company_keeps_counts_and_links(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    uploads: Path,
) -> None:
    owner = await signup(client, mailbox)
    await _seed(client, owner)
    backup = await _backup(client, owner, worker)
    assert backup["tables"]["leads"] == 2 and backup["requestedBy"] == "Owner"
    overview = (await client.get("/v1/business/backups", headers=owner.headers)).json()
    assert "ai_credentials" in overview["leftOut"][0]["tables"]
    assert "leads" in overview["included"] and "whatsapp_connections" not in overview["included"]

    # Stored encrypted: no customer name in the file, and it opens only with the company's key.
    [stored] = [p for p in uploads.rglob("*.janusbackup")]
    sealed = stored.read_bytes()
    assert sealed.startswith(crypto.MAGIC) and b"Meera" not in sealed
    with pytest.raises(ApiError):
        crypto.decrypt(os.urandom(32), io.BytesIO(sealed), io.BytesIO())
    key = os.urandom(32)
    copy = io.BytesIO()
    crypto.encrypt(key, io.BytesIO(b"x" * (crypto.PIECE + 10)), copy)
    with pytest.raises(ApiError):  # cut off after the first piece: noticed, not half-restored
        crypto.decrypt(
            key, io.BytesIO(copy.getvalue()[: 8 + 4 + 12 + crypto.PIECE + 16]), io.BytesIO()
        )

    before = await _counts(admin_engine, owner.tenant_id)
    restored = await client.post(
        f"/v1/business/backups/{backup['id']}/restore",
        headers=owner.headers,
        json={"mode": "new_company"},
    )
    assert restored.status_code == 202, restored.text
    job = restored.json()
    target = int(job["targetCompanyId"])
    assert target != owner.tenant_id and "(restored" in job["targetCompanyName"]
    assert await jobs.data_once(worker, wait=True)
    [done] = [
        j
        for j in (await client.get("/v1/business/backups/jobs", headers=owner.headers)).json()
        if j["id"] == job["id"]
    ]
    assert done["status"] == "done", done
    assert done["result"]["rows_left_out"] == 0, done["result"]

    assert await _counts(admin_engine, target) == before
    source_links = await _rows(admin_engine, RELATIONS, tenant=owner.tenant_id)
    target_links = await _rows(admin_engine, RELATIONS, tenant=target)
    assert source_links == target_links and len(target_links) == 1
    # New ids, nothing pointing back into the first company.
    crossing = await _one(
        admin_engine,
        "SELECT count(*) FROM leads l JOIN contacts c ON c.id = l.contact_id "
        "WHERE l.tenant_id = :t AND c.tenant_id <> :t",
        t=target,
    )
    assert crossing == 0
    me = (await client.get("/v1/me", headers=owner.headers)).json()
    assert any(t["id"] == str(target) and t["role"] == "owner" for t in me["tenants"])
    assert (
        await _one(
            admin_engine,
            "SELECT count(*) FROM audit_log WHERE action IN "
            "('company.backup_made', 'company.restore_requested', 'company.restore_new_done')",
        )
        >= 3
    )

    # Replacing this company's own records needs its name typed exactly.
    wrong = await client.post(
        f"/v1/business/backups/{backup['id']}/restore",
        headers=owner.headers,
        json={"mode": "replace", "confirmName": "mumbai traders"},
    )
    assert wrong.status_code == 400
    replace = await client.post(
        f"/v1/business/backups/{backup['id']}/restore",
        headers=owner.headers,
        json={"mode": "replace", "confirmName": "Mumbai Traders"},
    )
    assert replace.status_code == 202, replace.text
    assert await jobs.data_once(worker, wait=True)
    assert await _counts(admin_engine, owner.tenant_id) == before
    assert await _rows(admin_engine, RELATIONS, tenant=owner.tenant_id) == source_links


async def test_download_needs_the_password_again_and_works_once(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await _seed(client, owner)
    backup = await _backup(client, owner, worker)
    url = f"/v1/business/backups/{backup['id']}"
    refused = await client.post(
        f"{url}/download-pass", headers=owner.headers, json={"password": "wrong-password"}
    )
    assert refused.status_code == 400
    assert (
        await client.get(f"{url}/file", headers=owner.headers, params={"ticket": "x"})
    ).status_code == 403
    granted = await client.post(
        f"{url}/download-pass", headers=owner.headers, json={"password": PASSWORD}
    )
    assert granted.status_code == 200, granted.text
    ticket = granted.json()["ticket"]
    got = await client.get(f"{url}/file", headers=owner.headers, params={"ticket": ticket})
    assert got.status_code == 200, got.text
    with zipfile.ZipFile(io.BytesIO(got.content)) as archive:
        names = archive.namelist()
        assert "manifest.json" in names and "tables/leads.jsonl" in names
        assert b"Meera Traders" in archive.read("tables/contacts.jsonl")
    again = await client.get(f"{url}/file", headers=owner.headers, params={"ticket": ticket})
    assert again.status_code == 403
    assert (
        await _one(
            admin_engine,
            "SELECT count(*) FROM audit_log WHERE action = 'company.backup_downloaded'",
        )
        == 1
    )
    assert (
        await _one(
            admin_engine, "SELECT count(*) FROM audit_log WHERE action = 'company.reauth_failed'"
        )
        == 1
    )


async def test_only_the_owner_and_only_their_own_company(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    stranger = await signup(client, mailbox, "other@example.com")
    await _seed(client, owner)
    backup = await _backup(client, owner, worker)
    for method, path, body in (
        ("GET", "/v1/business/backups", None),
        ("POST", "/v1/business/backups", None),
        ("POST", f"/v1/business/backups/{backup['id']}/restore", {"mode": "new_company"}),
        ("POST", "/v1/business/sandbox", {"records": "sample"}),
    ):
        answer = await client.request(method, path, headers=admin, json=body)
        assert answer.status_code == 403, (path, answer.text)
    # Another company's Owner sees nothing of this one.
    theirs = await client.get("/v1/business/backups", headers=stranger.headers)
    assert theirs.status_code == 200 and theirs.json()["backups"] == []
    for path, body in (
        (f"/v1/business/backups/{backup['id']}/restore", {"mode": "new_company"}),
        (f"/v1/business/backups/{backup['id']}/download-pass", {"password": PASSWORD}),
    ):
        answer = await client.post(path, headers=stranger.headers, json=body)
        assert answer.status_code == 404, (path, answer.text)


async def test_sandbox_copies_the_company_and_never_sends(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def receive(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200)

    async def lookup(host: str, port: int) -> list[str]:
        return [PUBLIC]

    monkeypatch.setattr(webhooks, "TRANSPORT", httpx.MockTransport(receive))
    monkeypatch.setattr(webhooks, "RESOLVE", lookup)
    owner = await signup(client, mailbox)
    await _seed(client, owner)
    made = await client.post("/v1/business/sandbox", headers=owner.headers, json={"records": "all"})
    assert made.status_code == 202, made.text
    sandbox = made.json()["sandbox"]
    assert sandbox["name"] == "Mumbai Traders (Sandbox)"
    again = await client.post(
        "/v1/business/sandbox", headers=owner.headers, json={"records": "all"}
    )
    assert again.status_code == 409
    assert await jobs.data_once(worker, wait=True)
    box = int(sandbox["id"])
    assert await _counts(admin_engine, box) == await _counts(admin_engine, owner.tenant_id)

    me = (await client.get("/v1/me", headers=owner.headers)).json()
    [listed] = [t for t in me["tenants"] if t["id"] == str(box)]
    assert listed["sandbox"] is True and listed["role"] == "owner"
    switched = await client.post(
        "/v1/me/switch-tenant", headers=owner.headers, json={"tenant_id": box}
    )
    assert switched.status_code == 200, switched.text
    pair = switched.json()
    inside = Account(owner.email, pair["access_token"], pair["refresh_token"], owner.user_id, box)
    state = (await client.get("/v1/business/sandbox", headers=inside.headers)).json()
    assert state["isSandbox"] is True and state["source"]["name"] == "Mumbai Traders"
    nested = await client.post("/v1/business/sandbox", headers=inside.headers, json={})
    assert nested.status_code == 409

    # A webhook from the sandbox is never called; the run says why.
    workflow = await _flow(
        client,
        inside.headers,
        "Send to the ERP",
        {"type": "lead_created"},
        [_step("hook", "call_webhook", {"url": "https://hooks.example.com/janus"})],
    )
    lead = await client.post(
        "/v1/leads",
        headers={**inside.headers, "Idempotency-Key": "sandbox-1"},
        json={"name": "Test buyer", "phone": "9812345678"},
    )
    assert lead.status_code in (200, 201), lead.text
    assert await _drain(worker) == 1
    [run] = await _runs(client, inside.headers, workflow)
    assert run["steps"][0]["detail"] == NOT_SENT, run
    assert calls == []

    # The source company's own records are untouched by the sandbox.
    assert (
        await _one(
            admin_engine, "SELECT count(*) FROM leads WHERE tenant_id = :t", t=owner.tenant_id
        )
        == 2
    )

    # Back in the real company (switching ended the earlier session), the Owner deletes it.
    back = await client.post(
        "/v1/me/switch-tenant", headers=inside.headers, json={"tenant_id": owner.tenant_id}
    )
    assert back.status_code == 200, back.text
    owner.access = back.json()["access_token"]
    deleted = await client.delete("/v1/business/sandbox", headers=owner.headers)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["sandbox"] is None
    assert await jobs.data_once(worker, wait=True)
    assert await _one(admin_engine, "SELECT count(*) FROM leads WHERE tenant_id = :t", t=box) == 0
    me = (await client.get("/v1/me", headers=owner.headers)).json()
    assert all(t["status"] != "active" for t in me["tenants"] if t["id"] == str(box))
