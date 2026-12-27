"""The Owner's export of every record: asked for in the API, built by the worker, downloaded with
the Owner's own session, one at a time per business, and removed after 7 days."""

import csv
import io
import json
import os
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.business import export_jobs
from janus_api.core import blobstore
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_hr_records import _employee


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture(autouse=True)
def uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    return tmp_path


async def _audits(admin_engine: AsyncEngine, action: str) -> int:
    async with admin_engine.connect() as connection:
        return int(
            await connection.scalar(
                text("SELECT count(*) FROM audit_log WHERE action = :action"), {"action": action}
            )
            or 0
        )


async def _start(client: httpx.AsyncClient, owner: Account) -> dict[str, str]:
    started = await client.post("/v1/business/exports", headers=owner.headers)
    assert started.status_code == 202, started.text
    assert started.json()["status"] == "queued"
    return dict(started.json())


async def test_the_owner_exports_every_record_without_secrets(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    uploads: Path,
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "export-lead"},
        json={"name": "Meera Traders", "phone": "9876543210"},
    )
    assert lead.status_code == 201, lead.text
    seeded = await client.post(
        "/v1/hr/records/seed",
        headers=owner.headers,
        json={
            "records": {
                "employee": [_employee("emp-001", "Owner", "owner@example.com", None, 200000)]
            }
        },
    )
    assert seeded.status_code == 200, seeded.text

    spent = await client.post(
        "/v1/finance/expenses",
        headers=owner.headers,
        json={
            "date": "2026-10-02",
            "category": "Travel",
            "payee": "Taxi",
            "gstRate": 0,
            "paidFrom": "bank",
            "amount": "500",
        },
    )
    assert spent.status_code in (200, 201), spent.text
    # The saved workspace's own copy of a list the sheets have may be old: it is not exported.
    saved = await client.put(
        "/v1/workspace-state/janus.finance.v1",
        headers=owner.headers,
        json={
            "data": {"state": {"expenses": [], "vendors": [{"id": "v1"}]}, "version": 1},
            "expected_version": 0,
        },
    )
    assert saved.status_code == 200, saved.text

    # An admin manages the business but does not take a copy of all of it.
    assert (await client.post("/v1/business/exports", headers=admin)).status_code == 403
    assert (await client.get("/v1/business/exports", headers=admin)).status_code == 403

    job = await _start(client, owner)
    # Nothing to download until the worker has made it.
    early = await client.get(f"/v1/business/exports/{job['id']}/file", headers=owner.headers)
    assert early.status_code == 409, early.text

    assert await export_jobs.run_once(worker, wait=True) is True
    assert await export_jobs.run_once(worker, wait=True) is False

    listed = await client.get("/v1/business/exports", headers=owner.headers)
    assert listed.status_code == 200, listed.text
    ready = listed.json()[0]
    assert ready["status"] == "ready", ready
    assert ready["file_bytes"] > 0 and ready["rows_done"] >= 3
    assert ready["tables_done"] == ready["tables_total"] > 0
    assert ready["expires_at"] is not None
    assert "storage_key" not in ready

    path = f"/v1/business/exports/{job['id']}/file"
    assert (await client.get(path, headers=admin)).status_code == 403
    exported = await client.get(path, headers=owner.headers)
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"] == "application/zip"
    assert "janus-export" in exported.headers["content-disposition"]

    archive = zipfile.ZipFile(io.BytesIO(exported.content))
    names = set(archive.namelist())
    assert {"README.txt", "members.csv", "sales/leads.csv", "people/employee.csv"} <= names

    def rows(name: str) -> list[dict[str, str]]:
        return list(csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig"))))

    assert [row["name"] for row in rows("sales/contacts.csv")] == ["Meera Traders"]
    leads = rows("sales/leads.csv")
    assert [(row["contact_name"], row["contact_phone"]) for row in leads] == [
        ("Meera Traders", "+919876543210")
    ]
    assert [row["email"] for row in rows("people/employee.csv")] == ["owner@example.com"]
    assert {row["email"] for row in rows("members.csv")} == {
        "owner@example.com",
        "admin@example.com",
    }
    assert [row["payee"] for row in rows("finance/finance_expenses.csv")] == ["Taxi"]
    assert json.loads(archive.read("app-data/janus.finance.v1.json"))["state"] == {
        "vendors": [{"id": "v1"}]
    }
    for name in names:
        if name.endswith(".csv"):
            header = archive.read(name).decode("utf-8-sig").splitlines()[0]
            assert not any(
                word in header for word in ("password", "token", "secret", "_hash", "tenant_id")
            ), (name, header)

    assert await _audits(admin_engine, "business.export_requested") == 1
    assert await _audits(admin_engine, "business.exported") == 1
    assert await _audits(admin_engine, "business.export_downloaded") == 1
    assert (await client.get("/v1/business/exports", headers=owner.headers)).json()[0][
        "downloads"
    ] == 1


async def test_only_one_export_runs_at_a_time(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await _start(client, owner)
    second = await client.post("/v1/business/exports", headers=owner.headers)
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "export_running"

    # Once it is made, a new one may be asked for.
    assert await export_jobs.run_once(worker, wait=True) is True
    await _start(client, owner)
    exports = (await client.get("/v1/business/exports", headers=owner.headers)).json()
    assert [item["status"] for item in exports] == ["queued", "ready"]


async def test_expired_exports_lose_their_file(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    uploads: Path,
) -> None:
    owner = await signup(client, mailbox)
    job = await _start(client, owner)
    assert await export_jobs.run_once(worker, wait=True) is True
    stored = list((uploads / "business-exports").rglob("*.zip"))
    assert len(stored) == 1

    # Not yet due: nothing removed.
    assert await export_jobs.expire_once(worker) is False
    async with admin_engine.begin() as connection:
        await connection.execute(
            text("UPDATE business_exports SET expires_at = now() - interval '1 minute'")
        )
    assert await export_jobs.expire_once(worker) is True
    assert not stored[0].exists()

    listed = (await client.get("/v1/business/exports", headers=owner.headers)).json()
    assert listed[0]["status"] == "expired"
    gone = await client.get(f"/v1/business/exports/{job['id']}/file", headers=owner.headers)
    assert gone.status_code == 410, gone.text


async def test_someone_no_longer_owner_gets_nothing(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await _start(client, owner)
    # Between asking and the worker building it, the Owner was made an admin.
    async with admin_engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE memberships SET role_id = (SELECT id FROM roles WHERE name = 'admin'"
                " AND tenant_id IS NULL LIMIT 1) WHERE user_id = :user"
            ),
            {"user": owner.user_id},
        )
    assert await export_jobs.run_once(worker, wait=True) is True
    async with admin_engine.connect() as connection:
        status, error = (
            await connection.execute(text("SELECT status, error FROM business_exports"))
        ).one()
    assert status == "failed"
    assert "Owner" in error
