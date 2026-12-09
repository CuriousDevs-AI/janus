"""Company backups, restores and the sandbox: made by the worker under its restricted login,
stored encrypted, restored into a new company with every link translated, Owner only, one
company never sees another's, and a sandbox never sends."""

import hashlib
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

from janus_api.backup import crypto, jobs, plan
from janus_api.backup.sandbox import NOT_SENT
from janus_api.business import webhooks
from janus_api.core import blobstore
from janus_api.core.errors import ApiError
from tests.conftest import Mailbox
from tests.helpers import PASSWORD, Account, accept_new, invite, signup
from tests.test_crm_price_books_esign import _code, _png, _sent_quote
from tests.test_workflow_crm import _drain, _flow, _lead, _runs, _step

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


async def _plugin_sources(admin_engine: AsyncEngine, tenant: int) -> None:
    """The company's lead sources belong to a plugin sign-in, which no copy carries."""
    async with admin_engine.begin() as connection:
        plugin = await connection.scalar(
            text(
                "INSERT INTO plugin_connections (tenant_id, plugin, label)"
                " VALUES (:t, 'indiamart', 'IndiaMART') RETURNING id"
            ),
            {"t": tenant},
        )
        linked = await connection.execute(
            text("UPDATE source_connections SET plugin_connection_id = :p WHERE tenant_id = :t"),
            {"p": plugin, "t": tenant},
        )
        assert linked.rowcount > 0


async def _unlinked_sources(admin_engine: AsyncEngine, tenant: int) -> list[Any]:
    return await _rows(
        admin_engine,
        "SELECT plugin_connection_id FROM source_connections WHERE tenant_id = :t",
        t=tenant,
    )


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
    await _plugin_sources(admin_engine, owner.tenant_id)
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
    assert {row[0] for row in await _unlinked_sources(admin_engine, target)} == {None}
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

    # The copy is marked as one, and its Owner closes it from here once they keep this company.
    assert next(t for t in me["tenants"] if t["id"] == str(target))["restored"] is True
    assert done["closable"] is True
    close = f"/v1/business/backups/copies/{target}/close"
    name = done["targetCompanyName"]
    assert (
        await client.post(close, headers=owner.headers, json={"confirmName": "x"})
    ).status_code == 400
    not_a_copy = f"/v1/business/backups/copies/{owner.tenant_id}/close"
    refused = await client.post(not_a_copy, headers=owner.headers, json={"confirmName": "x"})
    assert refused.status_code == 404
    closed = await client.post(close, headers=owner.headers, json={"confirmName": name})
    assert closed.status_code == 204, closed.text
    me = (await client.get("/v1/me", headers=owner.headers)).json()
    assert not any(t["id"] == str(target) and t["status"] == "active" for t in me["tenants"])
    group = (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()
    assert [c["id"] for c in group["companies"]] == [str(owner.tenant_id)]
    assert await _counts(admin_engine, owner.tenant_id) == before

    # Replacing this company's own records needs its name typed exactly and the password again.
    url = f"/v1/business/backups/{backup['id']}/restore"
    for typed, status in (
        ({"confirmName": "mumbai traders", "password": PASSWORD}, 400),
        ({"confirmName": "Mumbai Traders"}, 403),
        ({"confirmName": "Mumbai Traders", "password": "wrong-password"}, 400),
    ):
        refused = await client.post(url, headers=owner.headers, json={"mode": "replace", **typed})
        assert refused.status_code == status, refused.text
    assert not await _rows(
        admin_engine, "SELECT id FROM company_data_jobs WHERE kind = 'restore_replace'"
    )
    replace = await client.post(
        url,
        headers=owner.headers,
        json={"mode": "replace", "confirmName": "Mumbai Traders", "password": PASSWORD},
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
    await _plugin_sources(admin_engine, owner.tenant_id)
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
    await _plugin_sources(admin_engine, owner.tenant_id)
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
    # Lead sources arrive without the plugin sign-in they belonged to.
    assert {row[0] for row in await _unlinked_sources(admin_engine, box)} == {None}

    me = (await client.get("/v1/me", headers=owner.headers)).json()
    [listed] = [t for t in me["tenants"] if t["id"] == str(box)]
    assert listed["sandbox"] is True and listed["role"] == "owner"
    # The Portfolio counts real companies only; a sandbox's id is not one of them.
    group = (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()
    assert [c["id"] for c in group["companies"]] == [str(owner.tenant_id)]
    opened = await client.get(
        f"/v1/portfolio/companies/{box}/opening-balances", headers=owner.headers
    )
    assert opened.status_code == 404, opened.text
    # Nor does the plan: a sandbox takes no company place, on the page or when one is added.
    usage = (await client.get("/v1/billing", headers=owner.headers)).json()["usage"]
    assert usage["companies"] == 1, usage
    assert [c["id"] for c in usage["byCompany"]] == [str(owner.tenant_id)]
    places = "SELECT companies FROM plan_usage(:t)"
    assert await _one(admin_engine, places, t=owner.tenant_id) == 1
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
    # Inside the sandbox too; Business Management there still reads the sandbox itself.
    group = (await client.get("/v1/portfolio/summary", headers=inside.headers)).json()
    assert [c["id"] for c in group["companies"]] == [str(owner.tenant_id)]
    here = await client.get("/v1/portfolio/summary?company=current", headers=inside.headers)
    assert [c["id"] for c in here.json()["companies"]] == [str(box)]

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
    # A deleted sandbox is not a company archived by the plan, waiting to come back.
    assert (await client.get("/v1/billing", headers=owner.headers)).json()["archived"] == []


# --- Every stored file and every id inside settings ----------------------------------------------


async def _restore_new(
    client: httpx.AsyncClient,
    owner: Account,
    backup: dict[str, Any],
    worker: async_sessionmaker[AsyncSession],
) -> tuple[Account, dict[str, Any]]:
    """Restores the backup into a new company; the Owner, signed in there, and the result."""
    restored = await client.post(
        f"/v1/business/backups/{backup['id']}/restore",
        headers=owner.headers,
        json={"mode": "new_company"},
    )
    assert restored.status_code == 202, restored.text
    job = restored.json()
    target = int(job["targetCompanyId"])
    assert await jobs.data_once(worker, wait=True)
    [done] = [
        j
        for j in (await client.get("/v1/business/backups/jobs", headers=owner.headers)).json()
        if j["id"] == job["id"]
    ]
    assert done["status"] == "done", done
    # The worker may write every table a backup covers: none is skipped without a word.
    assert done["result"]["skipped_tables"] == [], done["result"]
    switched = await client.post(
        "/v1/me/switch-tenant", headers=owner.headers, json={"tenant_id": target}
    )
    assert switched.status_code == 200, switched.text
    pair = switched.json()
    inside = Account(
        owner.email, pair["access_token"], pair["refresh_token"], owner.user_id, target
    )
    return inside, dict(done["result"])


async def _back(client: httpx.AsyncClient, inside: Account, owner: Account) -> dict[str, str]:
    """Back in the first company (switching ended the earlier session)."""
    back = await client.post(
        "/v1/me/switch-tenant", headers=inside.headers, json={"tenant_id": owner.tenant_id}
    )
    assert back.status_code == 200, back.text
    return {"Authorization": f"Bearer {back.json()['access_token']}"}


async def test_the_worker_reads_people_names_but_never_their_sign_in_secrets(
    admin_engine: AsyncEngine,
) -> None:
    rows = await _rows(
        admin_engine,
        "SELECT column_name, has_column_privilege('janus_worker', 'public.users', column_name, "
        "'SELECT') FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'users'",
    )
    readable = {name for name, allowed in rows if allowed}
    assert readable == {"id", "name", "email", "phone", "email_verified_at"}
    assert not await _one(
        admin_engine, "SELECT has_table_privilege('janus_worker', 'users', 'SELECT')"
    )
    assert not await _one(
        admin_engine, "SELECT count(*) FROM company_backup_worker_grants WHERE object = 'users'"
    )


def test_ids_inside_json_are_translated_or_removed() -> None:
    known = {
        ("message_templates", 7): 70,
        ("crm_workspaces", 3): 30,
        ("crm_custom_field_defs", 5): 50,
    }

    def translate(table: str, old: int) -> int | None:
        return known.get((table, old))

    actions = [
        {"action": "send_email", "config": {"to": "12", "templateId": "7"}},
        {"action": "send_email", "config": {"to": "12", "templateId": 8}},
        {
            "action": "if_else",
            "config": {"rules": [{"field": "lead.workspace", "op": "eq", "value": "3"}]},
            "yes": [{"action": "enroll_in_sequence", "config": {"sequenceId": "4"}}],
        },
        {"action": "assign_owner", "config": {"ownerId": "round_robin"}},
    ]
    out, removed = plan.remap_json(
        actions, plan.JSON_REFS[("automation_workflows", "actions")], translate
    )
    assert out[0]["config"] == {"to": "12", "templateId": "70"}  # people's ids stay as they are
    assert out[1]["config"] == {"to": "12"}
    assert out[2]["config"]["rules"][0]["value"] == "30"
    assert out[2]["yes"][0]["config"] == {}
    assert out[3] == actions[3] and removed == 2
    sections = [{"title": "Order", "fields": ["cf:5", "cf:6", "site_name"]}]
    out, removed = plan.remap_json(
        sections, plan.JSON_REFS[("crm_page_layouts", "sections")], translate
    )
    assert out == [{"title": "Order", "fields": ["cf:50", "site_name"]}] and removed == 1
    rules = {"customFields": [{"fieldId": "5", "points": 10}, {"fieldId": "6", "points": 5}]}
    out, removed = plan.remap_json(
        rules, plan.JSON_REFS[("crm_scoring_versions", "rules")], translate
    )
    assert out == {"customFields": [{"fieldId": "50", "points": 10}]} and removed == 1


@pytest.fixture
async def products_cleared(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """Products are not cleared by the shared clean-up (no tenant cascade)."""
    yield
    async with admin_engine.begin() as conn:
        await conn.execute(text("TRUNCATE crm_products CASCADE"))


async def test_a_signed_quote_comes_back_with_both_pdfs_and_its_hashes_still_match(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    uploads: Path,
    products_cleared: None,
) -> None:
    owner = await signup(client, mailbox)
    quote_id, token = await _sent_quote(client, mailbox, owner.headers, "bk-1")
    base = f"/v1/public/quotes/{token}"
    who = {"name": "Ravi Kumar", "email": "ravi@buyer.example", "version": 1}
    assert (await client.post(f"{base}/sign/start", json=who)).status_code == 200
    sign = {**who, "signature": _png(), "agree": True, "code": _code(mailbox, who["email"])}
    signed = await client.post(f"{base}/sign", json=sign)
    assert signed.status_code == 200, signed.text
    before = (await client.get(f"/v1/quotes/{quote_id}/signature", headers=owner.headers)).json()
    assert before["signed"]["originalCheck"]["ok"] and before["signed"]["signedCheck"]["ok"]

    backup = await _backup(client, owner, worker)
    assert backup["files"] >= 3  # the quotation PDF, the signed copy and the drawn signature
    inside, result = await _restore_new(client, owner, backup, worker)
    assert result["rows_left_out"] == 0 and result["links_cleared"] == 0, result

    [new_quote] = await _rows(
        admin_engine, "SELECT id FROM crm_quotes WHERE tenant_id = :t", t=inside.tenant_id
    )
    new_id = int(new_quote[0])
    panel = await client.get(f"/v1/quotes/{new_id}/signature", headers=inside.headers)
    assert panel.status_code == 200, panel.text
    after = panel.json()["signed"]
    assert after["originalCheck"]["ok"] and after["signedCheck"]["ok"], after
    assert after["originalPdfSha256"] == before["signed"]["originalPdfSha256"]
    assert after["signedPdfSha256"] == before["signed"]["signedPdfSha256"]
    assert [s["name"] for s in after["signatures"]] == ["Ravi Kumar"]
    copy = await client.get(f"/v1/quotes/{new_id}/signed-pdf", headers=inside.headers)
    assert copy.status_code == 200
    assert hashlib.sha256(copy.content).hexdigest() == after["signedPdfSha256"]

    # Every key is the new company's own copy; a file two columns shared is stored once.
    [esign] = await _rows(
        admin_engine,
        "SELECT e.original_pdf_key, e.signed_pdf_key, v.pdf_key, s.signature_key "
        "FROM crm_quote_esign e "
        "JOIN crm_quote_versions v ON v.quote_id = e.quote_id AND v.version = e.version "
        "JOIN crm_quote_signatures s ON s.quote_id = e.quote_id "
        "WHERE e.tenant_id = :t",
        t=inside.tenant_id,
    )
    assert all(str(key).startswith(f"restored/{inside.tenant_id}/") for key in esign)
    [source] = await _rows(
        admin_engine,
        "SELECT e.original_pdf_key, v.pdf_key FROM crm_quote_esign e "
        "JOIN crm_quote_versions v ON v.quote_id = e.quote_id AND v.version = e.version "
        "WHERE e.tenant_id = :t",
        t=owner.tenant_id,
    )
    assert (esign[0] == esign[2]) == (source[0] == source[1])
    # The first company's quote is untouched and still checks out; it cannot open the copy.
    first = await _back(client, inside, owner)
    still = (await client.get(f"/v1/quotes/{quote_id}/signature", headers=first)).json()
    assert still["signed"]["originalCheck"]["ok"] and still["signed"]["signedCheck"]["ok"]
    assert (await client.get(f"/v1/quotes/{new_id}/signature", headers=first)).status_code == 404


async def test_workflows_and_page_layouts_point_at_the_restored_records(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    h = owner.headers
    [workspace] = await _rows(
        admin_engine,
        "SELECT id FROM crm_workspaces WHERE tenant_id = :t AND is_default",
        t=owner.tenant_id,
    )
    template = await client.post(
        "/v1/templates",
        headers=h,
        json={
            "name": "New lead alert",
            "channel": "email",
            "subject": "New lead: {{lead.name}}",
            "bodyText": "Call {{contact.first_name}} today.",
        },
    )
    assert template.status_code == 201, template.text
    template_id = str(template.json()["id"])
    workflow = await _flow(
        client,
        h,
        "Tell me about new leads",
        {"type": "lead_created", "workspaceId": str(workspace[0])},
        [
            _step("stage", "update_lead_stage", {"stage": "contacted"}),
            _step("mail", "send_email", {"to": str(owner.user_id), "templateId": template_id}),
        ],
    )
    fields = []
    for name in ("Fabric", "Metres"):
        made = await client.post(
            "/v1/custom-fields",
            headers=h,
            json={"entityType": "lead", "fieldName": name, "fieldType": "text"},
        )
        assert made.status_code in (200, 201), made.text
        fields.append(str(made.json()["id"]))
    layout = {"sections": [{"title": "Order", "fields": [f"cf:{fields[1]}", f"cf:{fields[0]}"]}]}
    saved = await client.put("/v1/page-layouts/lead", headers=h, json=layout)
    assert saved.status_code == 200, saved.text
    # A layout entry for a field that no longer exists, written straight in (as an old layout
    # would hold it): it is removed on restore and counted, never pointed elsewhere.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE crm_page_layouts SET sections = jsonb_set(sections, '{0,fields}', "
                "(sections->0->'fields') || '\"cf:999999\"'::jsonb) WHERE tenant_id = :t"
            ),
            {"t": owner.tenant_id},
        )

    backup = await _backup(client, owner, worker)
    inside, result = await _restore_new(client, owner, backup, worker)
    assert result["links_cleared"] == 1, result
    assert result["links_cleared_in"] == {"crm_page_layouts.sections": 1}
    target = inside.tenant_id

    # The workflow's template and CRM workspace are the new company's own.
    new_template = await _one(
        admin_engine,
        "SELECT id FROM message_templates WHERE tenant_id = :t AND name = 'New lead alert'",
        t=target,
    )
    new_workspace = await _one(
        admin_engine, "SELECT id FROM crm_workspaces WHERE tenant_id = :t AND is_default", t=target
    )
    for table in ("automation_workflows", "automation_workflow_versions"):
        [(trigger, actions)] = await _rows(
            admin_engine, f"SELECT trigger, actions FROM {table} WHERE tenant_id = :t", t=target
        )
        assert trigger["workspaceId"] == str(new_workspace), table
        assert actions[1]["config"] == {"to": str(owner.user_id), "templateId": str(new_template)}

    # ...and it still runs there: a new lead moves stage and the email uses the template.
    [new_flow] = await _rows(
        admin_engine, "SELECT id FROM automation_workflows WHERE tenant_id = :t", t=target
    )
    before = len(mailbox.messages)
    lead = await _lead(client, inside, "after-restore")
    assert await _drain(worker) >= 1
    [run] = await _runs(client, inside.headers, str(new_flow[0]))
    assert run["status"] == "completed", run
    assert [(to, subject) for to, subject, _ in mailbox.messages[before:]] == [
        (owner.email, "New lead: Buyer after-restore")
    ]
    stage = await _one(admin_engine, "SELECT stage FROM leads WHERE id = :i", i=int(lead["id"]))
    assert stage == "contacted"

    # The page layout names the new company's custom fields, in the same order.
    got = (await client.get("/v1/page-layouts/lead", headers=inside.headers)).json()
    assert got["isDefault"] is False
    assert [[f["label"] for f in s["fields"]] for s in got["sections"]] == [["Metres", "Fabric"]]
    [sections] = await _rows(
        admin_engine, "SELECT sections FROM crm_page_layouts WHERE tenant_id = :t", t=target
    )
    refs = sections[0][0]["fields"]
    own = {
        f"cf:{row[0]}"
        for row in await _rows(
            admin_engine, "SELECT id FROM crm_custom_field_defs WHERE tenant_id = :t", t=target
        )
    }
    assert len(refs) == 2 and set(refs) <= own
    assert not set(refs) & {f"cf:{fields[0]}", f"cf:{fields[1]}"}

    # The first company's workflow did not fire for the other company's lead, and its own
    # layout still names its own fields.
    first = await _back(client, inside, owner)
    assert await _runs(client, first, workflow) == []
    mine = (await client.get("/v1/page-layouts/lead", headers=first)).json()
    assert [[f["label"] for f in s["fields"]] for s in mine["sections"]] == [["Metres", "Fabric"]]
