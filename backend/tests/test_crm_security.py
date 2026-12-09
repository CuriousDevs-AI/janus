"""CRM security, from the audit of 29 Nov 2026: each person works within their own reach.

One company: the owner, Arjun (sales manager) with Priya in his team, and Rohan, a rep in no
team. A rep sees her own records, a manager his team's, owners and admins everything; what
hangs off a record follows the record; company-wide set-up is a manager's.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.business.engine import run_once
from janus_api.core.errors import ApiError
from janus_api.crm import attachments
from janus_api.crm import service as crm_service
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_workflow_runner import worker  # noqa: F401


@dataclass
class Crew:
    client: httpx.AsyncClient
    owner: Account
    arjun: dict[str, str]
    priya: dict[str, str]
    rohan: dict[str, str]
    ids: dict[str, str]

    async def lead(self, headers: dict[str, str], key: str, phone: str) -> dict[str, Any]:
        made = await self.client.post(
            "/v1/leads",
            headers={**headers, "Idempotency-Key": key},
            json={"name": f"Buyer {key}", "phone": phone},
        )
        assert made.status_code in (200, 201), made.text
        return dict(made.json())


@pytest.fixture(autouse=True)
async def clear_company_lists(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """Tags and products are not cleared by the shared clean-up (no tenant cascade)."""
    yield
    async with admin_engine.begin() as conn:
        await conn.execute(text("TRUNCATE crm_tags, crm_products CASCADE"))


@pytest.fixture
async def crew(client: httpx.AsyncClient, mailbox: Mailbox) -> Crew:
    owner = await signup(client, mailbox)
    arjun = await accept_new(
        client, await invite(client, mailbox, owner, "arjun@example.com", "manager")
    )
    priya = await accept_new(client, await invite(client, mailbox, owner, "priya@example.com"))
    rohan = await accept_new(client, await invite(client, mailbox, owner, "rohan@example.com"))
    ids = {
        name: (await client.get("/v1/me", headers=h)).json()["user"]["id"]
        for name, h in (("arjun", arjun), ("priya", priya), ("rohan", rohan))
    }
    members = {
        m["email"]: m["id"] for m in (await client.get("/v1/members", headers=owner.headers)).json()
    }
    team = await client.post("/v1/teams", headers=owner.headers, json={"name": "West sales"})
    assert team.status_code == 201, team.text
    for email in ("arjun@example.com", "priya@example.com"):
        added = await client.put(
            f"/v1/teams/{team.json()['id']}/members/{members[email]}", headers=owner.headers
        )
        assert added.status_code == 204, added.text
    return Crew(client, owner, arjun, priya, rohan, ids)


async def test_a_manager_assigns_only_his_teams_leads_within_his_team(crew: Crew) -> None:
    c = crew.client
    rohans = await crew.lead(crew.rohan, "r1", "9800010001")
    priyas = await crew.lead(crew.priya, "p1", "9800010002")
    # Rohan's lead is out of Arjun's reach: he cannot pull it into his team.
    taken = await c.post(
        "/v1/leads/assign",
        headers=crew.arjun,
        json={"leadIds": [rohans["id"]], "ownerId": crew.ids["arjun"]},
    )
    assert taken.status_code == 404
    # Nor hand his team's lead to someone outside it.
    out = await c.post(
        "/v1/leads/assign",
        headers=crew.arjun,
        json={"leadIds": [priyas["id"]], "ownerId": crew.ids["rohan"]},
    )
    assert out.status_code == 403 and "not in your team" in out.json()["error"]["message"]
    moved = await c.post(
        "/v1/leads/assign",
        headers=crew.arjun,
        json={"leadIds": [priyas["id"]], "ownerId": crew.ids["arjun"]},
    )
    assert moved.status_code == 200, moved.text
    # Through customers too: nothing of Rohan's moves.
    bulk = await c.post(
        "/v1/contacts/bulk-assign",
        headers=crew.arjun,
        json={"contactIds": [rohans["customerId"]], "ownerId": crew.ids["arjun"]},
    )
    assert bulk.status_code == 200 and bulk.json()["affected"] == 0
    still = await c.get(f"/v1/leads/{rohans['id']}", headers=crew.rohan)
    assert still.json()["ownerId"] == crew.ids["rohan"]


async def test_files_feedback_and_custom_values_follow_their_record(crew: Crew) -> None:
    c, o = crew.client, crew.owner.headers
    rohans = await crew.lead(crew.rohan, "r2", "9800010003")
    lead, contact = rohans["id"], rohans["customerId"]
    uploaded = await c.post(
        f"/v1/attachments/lead/{lead}",
        headers=o,
        files={"file": ("price.txt", b"confidential price sheet", "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    file_id = uploaded.json()["id"]
    field = await c.post(
        "/v1/custom-fields",
        headers=o,
        json={"entityType": "lead", "fieldName": "Budget", "fieldType": "text"},
    )
    assert field.status_code == 201, field.text
    p = crew.priya
    for method, url, extra in (
        ("GET", f"/v1/attachments/lead/{lead}", {}),
        ("GET", f"/v1/attachments/{file_id}/file", {}),
        ("DELETE", f"/v1/attachments/{file_id}", {}),
        (
            "POST",
            f"/v1/attachments/lead/{lead}",
            {"files": {"file": ("x.txt", b"x", "text/plain")}},
        ),
        ("GET", f"/v1/contacts/{contact}/entries", {}),
        (
            "POST",
            f"/v1/contacts/{contact}/entries",
            {"json": {"entryType": "issue", "subject": "Late delivery"}},
        ),
        ("GET", f"/v1/custom-field-values/lead/{lead}", {}),
        (
            "PUT",
            f"/v1/custom-field-values/lead/{lead}/{field.json()['id']}",
            {"json": {"valueText": "1"}},
        ),
    ):
        got = await c.request(method, url, headers=p, **extra)
        assert got.status_code == 404, (method, url, got.status_code, got.text)
    # Rohan, whose lead it is, still has it.
    mine = await c.get(f"/v1/attachments/lead/{lead}", headers=crew.rohan)
    assert [a["id"] for a in mine.json()] == [file_id]


async def test_an_uploaded_page_or_drawing_downloads_and_never_runs(crew: Crew) -> None:
    c, o = crew.client, crew.owner.headers
    lead = (await crew.lead(crew.rohan, "r9", "9800010009"))["id"]
    script = b"<script>document.title='ran'</script>"
    for name, kind, inline in (
        ("page.html", "text/html", False),
        ("logo.svg", "image/svg+xml", False),
        ("notes.txt", "text/plain", False),
        ("photo.png", "image/png", True),
        ("quote.pdf", "application/pdf", True),
    ):
        made = await c.post(
            f"/v1/attachments/lead/{lead}", headers=crew.rohan, files={"file": (name, script, kind)}
        )
        assert made.status_code == 201, made.text
        got = await c.get(f"/v1/attachments/{made.json()['id']}/file", headers=o)
        assert got.status_code == 200
        # Sandboxed, and never framed on the API's address: Janus shows it through its web bridge,
        # which allows its own pages only (app/api/backend/[...path]/route.ts).
        assert got.headers["content-security-policy"] == "sandbox; frame-ancestors 'none'"
        assert got.headers["x-frame-options"] == "DENY"
        assert got.headers["x-content-type-options"] == "nosniff"
        if inline:
            assert got.headers["content-type"] == kind
            assert got.headers["content-disposition"].startswith("inline;")
        else:
            assert got.headers["content-type"] == "application/octet-stream", name
            assert got.headers["content-disposition"].startswith("attachment;"), name
        assert got.content == script


async def test_company_wide_setup_is_for_managers(crew: Crew) -> None:
    c, o, p = crew.client, crew.owner.headers, crew.priya
    product = await c.post(
        "/v1/products", headers=o, json={"name": "Poplin", "unitPrice": "185.50"}
    )
    assert product.status_code == 201, product.text
    pid = product.json()["id"]
    tag = await c.post("/v1/tags", headers=o, json={"name": "VIP"})
    assert tag.status_code == 201, tag.text
    refused = [
        await c.post("/v1/products", headers=p, json={"name": "Mine", "unitPrice": "1"}),
        await c.patch(f"/v1/products/{pid}", headers=p, json={"unitPrice": "1"}),
        await c.delete(f"/v1/products/{pid}", headers=p),
        await c.post(
            "/v1/custom-fields",
            headers=p,
            json={"entityType": "lead", "fieldName": "X", "fieldType": "text"},
        ),
        await c.post("/v1/web-forms", headers=p, json={"name": "Spam", "slug": "spam-form"}),
        await c.delete(f"/v1/tags/{tag.json()['id']}", headers=p),
    ]
    assert [r.status_code for r in refused] == [403] * len(refused), [r.text for r in refused]
    # A manager may set prices (he approves discounts).
    priced = await c.patch(f"/v1/products/{pid}", headers=crew.arjun, json={"unitPrice": "190"})
    assert priced.status_code == 200 and priced.json()["unitPrice"] == "190.00"
    # Tagging needs the record: Priya cannot tag Rohan's lead.
    rohans = await crew.lead(crew.rohan, "r3", "9800010004")
    tagged = await c.post(
        f"/v1/leads/{rohans['id']}/tags", headers=p, json={"tagId": tag.json()["id"]}
    )
    assert tagged.status_code == 404


async def test_typing_another_reps_customer_does_not_take_them(crew: Crew) -> None:
    c = crew.client
    rohans = await crew.lead(crew.rohan, "r4", "9800010005")
    taken = await c.post(
        "/v1/leads",
        headers={**crew.priya, "Idempotency-Key": "p4"},
        json={"name": "Someone else", "phone": "+91 98000 10005"},
    )
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "customer_taken"
    assert "Member" in taken.json()["error"]["message"]  # Rohan's display name
    kept = await c.get(f"/v1/leads/{rohans['id']}", headers=crew.rohan)
    assert kept.json()["contactName"] == "Buyer r4"


async def test_deleting_leads_needs_a_manager(crew: Crew) -> None:
    c = crew.client
    priyas = await crew.lead(crew.priya, "p5", "9800010006")
    one = await c.delete(f"/v1/leads/{priyas['id']}", headers=crew.priya)
    bulk = await c.post(
        "/v1/leads/bulk-delete", headers=crew.priya, json={"leadIds": [priyas["id"]]}
    )
    assert (one.status_code, bulk.status_code) == (403, 403)
    gone = await c.post(
        "/v1/leads/bulk-delete", headers=crew.arjun, json={"leadIds": [priyas["id"]]}
    )
    assert gone.status_code == 200 and gone.json()["affected"] == 1


async def test_deleting_a_lead_or_customer_removes_their_documents_and_files(
    crew: Crew, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(attachments, "UPLOAD_DIR", str(tmp_path))
    c, o = crew.client, crew.owner.headers
    made = await crew.lead(o, "doc-1", "9800010021")
    lead, customer = made["id"], made["customerId"]

    async def upload(kind: str, record: str, name: str) -> str:
        sent = await c.post(
            f"/v1/attachments/{kind}/{record}",
            headers=o,
            files={"file": (name, b"price sheet", "text/plain")},
        )
        assert sent.status_code == 201, sent.text
        return str(sent.json()["id"])

    kept = await upload("lead", lead, "kept.txt")
    await upload("lead", lead, "quote.txt")
    await upload("contact", customer, "kyc.txt")
    # One document deleted on its own goes with its file.
    assert (await c.delete(f"/v1/attachments/{kept}", headers=o)).status_code == 204
    assert sorted(p.name for p in tmp_path.rglob("*.txt")) == ["kyc.txt", "quote.txt"]

    assert (await c.delete(f"/v1/leads/{lead}", headers=o)).status_code == 204
    assert [p.name for p in tmp_path.rglob("*.txt")] == ["kyc.txt"]
    assert (await c.delete(f"/v1/contacts/{customer}", headers=o)).status_code == 204
    assert list(tmp_path.rglob("*.txt")) == []
    async with admin_engine.connect() as conn:
        left = await conn.scalar(
            text("SELECT count(*) FROM crm_attachments WHERE tenant_id = :t"),
            {"t": crew.owner.tenant_id},
        )
    assert left == 0


async def test_document_files_go_only_when_the_whole_request_commits(
    crew: Crew, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A savepoint is not the commit: a customer delete that fails after its savepoint keeps the
    file, and a savepoint rolled back later in a committed lead delete does not keep its files."""
    monkeypatch.setattr(attachments, "UPLOAD_DIR", str(tmp_path))
    c, o = crew.client, crew.owner.headers
    made = await crew.lead(o, "doc-2", "9800010022")
    lead, customer = made["id"], made["customerId"]
    for kind, entity, name in (("contact", customer, "kyc.txt"), ("lead", lead, "quote.txt")):
        sent = await c.post(
            f"/v1/attachments/{kind}/{entity}",
            headers=o,
            files={"file": (name, b"x", "text/plain")},
        )
        assert sent.status_code == 201, sent.text

    # The lead delete commits; another savepoint is rolled back after its documents went.
    end_runs = crm_service.end_runs_about

    async def then_a_savepoint_rolled_back(db: AsyncSession, *args: Any, **kw: Any) -> None:
        await end_runs(db, *args, **kw)
        await (await db.begin_nested()).rollback()

    monkeypatch.setattr(crm_service, "end_runs_about", then_a_savepoint_rolled_back)
    assert (await c.delete(f"/v1/leads/{lead}", headers=o)).status_code == 204
    assert [p.name for p in tmp_path.rglob("*.txt")] == ["kyc.txt"]

    # The customer delete fails after its savepoint, before the request commits.
    record = crm_service.record

    def fail_at_the_end(db: AsyncSession, action: str, **kw: Any) -> None:
        if action == "contact.deleted":
            raise ApiError("failed", "The request failed.", 500)
        record(db, action, **kw)

    monkeypatch.setattr(crm_service, "record", fail_at_the_end)
    assert (await c.delete(f"/v1/contacts/{customer}", headers=o)).status_code == 500
    monkeypatch.setattr(crm_service, "record", record)
    listed = await c.get(f"/v1/attachments/contact/{customer}", headers=o)
    assert [doc["filename"] for doc in listed.json()] == ["kyc.txt"]
    kept = await c.get(f"/v1/attachments/{listed.json()[0]['id']}/file", headers=o)
    assert kept.status_code == 200 and kept.content == b"x"

    assert (await c.delete(f"/v1/contacts/{customer}", headers=o)).status_code == 204
    assert list(tmp_path.rglob("*.txt")) == []


async def test_a_file_storage_will_not_remove_is_logged_and_removed_later(
    crew: Crew,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(attachments, "UPLOAD_DIR", str(tmp_path))
    c, o = crew.client, crew.owner.headers
    made = await crew.lead(o, "doc-3", "9800010023")
    sent = await c.post(
        f"/v1/attachments/lead/{made['id']}",
        headers=o,
        files={"file": ("pan-copy.txt", b"x", "text/plain")},
    )
    assert sent.status_code == 201, sent.text
    [path] = list(tmp_path.rglob("pan-copy.txt"))

    async def queued() -> list[Any]:
        async with admin_engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT storage_key, tries FROM stored_file_removals WHERE tenant_id = :t"),
                {"t": crew.owner.tenant_id},
            )
            return list(rows.all())

    path.parent.chmod(0o500)  # Storage turns read-only.
    try:
        assert (
            await c.delete(f"/v1/attachments/{sent.json()['id']}", headers=o)
        ).status_code == 204
        assert path.exists()
        refused = [
            r.getMessage() for r in caplog.records if "stored_file_not_removed" in r.getMessage()
        ]
        assert refused and "pan-copy" not in refused[0]
        assert [tries for _, tries in await queued()] == [0]
        # The worker tries again and keeps it while storage still refuses.
        assert await attachments.removals_once(worker) is True
        assert [tries for _, tries in await queued()] == [1]
        assert await attachments.removals_once(worker) is False  # Not due for ten minutes.
    finally:
        path.parent.chmod(0o700)
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE stored_file_removals SET next_try_at = now()"))
    assert await attachments.removals_once(worker) is True
    assert not path.exists() and await queued() == []


async def test_targets_are_set_within_reach_and_quotas_stay_private(crew: Crew) -> None:
    c, a = crew.client, crew.arjun
    period = {"period": "2026-12", "targetAmount": "500000"}
    company = await c.post("/v1/targets", headers=a, json={**period, "ownerId": None})
    outside = await c.post("/v1/targets", headers=a, json={**period, "ownerId": crew.ids["rohan"]})
    nobody = await c.post("/v1/targets", headers=a, json={**period, "ownerId": "999999"})
    assert (company.status_code, outside.status_code, nobody.status_code) == (403, 403, 422)
    for who in ("priya", "arjun"):
        ok = await c.post("/v1/targets", headers=a, json={**period, "ownerId": crew.ids[who]})
        assert ok.status_code == 201, ok.text
    for who in ("rohan",):
        ok = await c.post(
            "/v1/targets", headers=crew.owner.headers, json={**period, "ownerId": crew.ids[who]}
        )
        assert ok.status_code == 201, ok.text
    whole = await c.post(
        "/v1/targets", headers=crew.owner.headers, json={**period, "ownerId": None}
    )
    assert whole.status_code == 201, whole.text
    # The manager cannot change the company target either.
    changed = await c.post("/v1/targets", headers=a, json={**period, "ownerId": None})
    assert changed.status_code == 403
    # Priya sees her own target and the company's, not her colleagues' quotas.
    seen = (await c.get("/v1/targets?period=2026-12", headers=crew.priya)).json()
    assert sorted(t["ownerId"] or "company" for t in seen) == sorted(["company", crew.ids["priya"]])


async def test_a_managers_workflow_stays_within_his_team(
    crew: Crew,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
) -> None:
    c, a = crew.client, crew.arjun
    rohans = await crew.lead(crew.rohan, "r6", "9800010007")
    priyas = await crew.lead(crew.priya, "p6", "9800010008")
    picker = (await c.get("/v1/business/automation-records?type=lead", headers=a)).json()
    assert priyas["id"] in [r["id"] for r in picker] and rohans["id"] not in [
        r["id"] for r in picker
    ]
    made = await c.post(
        "/v1/business/automations",
        headers=a,
        json={
            "name": "Tag new leads",
            "trigger": {"type": "lead_created"},
            "actions": [{"id": "t", "action": "add_tag", "config": {"tagName": "fresh"}}],
            "requiresApproval": False,
        },
    )
    assert made.status_code == 201, made.text
    flow = made.json()["id"]
    test = await c.post(
        f"/v1/business/automations/{flow}/test",
        headers=a,
        json={"recordType": "lead", "recordId": int(rohans["id"])},
    )
    assert test.status_code == 404
    published = await c.post(f"/v1/business/automations/{flow}/publish", headers=a, json={})
    assert published.status_code == 200, published.text
    await crew.lead(crew.rohan, "r7", "9800010009")
    await crew.lead(crew.priya, "p7", "9800010010")
    while await run_once(worker):
        pass
    runs = (await c.get(f"/v1/business/automations/{flow}/runs", headers=a)).json()
    assert sorted(r["status"] for r in runs) == ["completed", "skipped"]


async def test_hr_team_knowledge_never_reaches_employees(crew: Crew) -> None:
    c, o = crew.client, crew.owner.headers
    made = await c.post(
        "/v1/knowledge/sources/text",
        headers=o,
        json={
            "name": "Salary bands 2026",
            "body": "Sales executive band 3.6 to 5 lakh; sales manager 9 to 14 lakh.",
            "area": "hr-private",
        },
    )
    assert made.status_code == 201, made.text
    employee = await c.get("/v1/knowledge/sources?area=hr-people", headers=crew.priya)
    assert [s["name"] for s in employee.json()["sources"]] == []
    found = await c.post(
        "/v1/knowledge/search", headers=crew.priya, json={"q": "salary band sales manager"}
    )
    assert found.json()["hits"] == []
    hidden = await c.get(f"/v1/knowledge/sources/{made.json()['id']}", headers=crew.priya)
    assert hidden.status_code == 404
    hr = await c.get("/v1/knowledge/sources?area=hr-people", headers=o)
    assert [s["name"] for s in hr.json()["sources"]] == ["Salary bands 2026"]
