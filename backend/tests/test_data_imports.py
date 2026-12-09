"""The guided importer: big files read in the worker, columns guessed (Hindi too), saved
templates, duplicates merged or skipped, the dry run, the background import and its undo."""

import io
import os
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

from janus_api.core import blobstore
from janus_api.imports import reader
from janus_api.imports.fields import detect
from janus_api.imports.worker import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, signup


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture(autouse=True)
def uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    return tmp_path


async def drain(worker: async_sessionmaker[AsyncSession]) -> None:
    for _ in range(10_000):
        if not await run_once(worker):
            return
    raise AssertionError("The import never settled")


async def upload(
    client: httpx.AsyncClient,
    owner: Account,
    body: bytes,
    *,
    system: str = "generic",
    obj: str = "leads",
    name: str = "leads.csv",
    content_type: str = "text/csv",
) -> dict[str, Any]:
    response = await client.post(
        "/v1/imports",
        params={"system": system, "object": obj, "fileName": name},
        content=body,
        headers={**owner.headers, "Content-Type": content_type},
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


async def get(client: httpx.AsyncClient, owner: Account, import_id: str) -> dict[str, Any]:
    response = await client.get(f"/v1/imports/{import_id}", headers=owner.headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def settle(
    client: httpx.AsyncClient,
    owner: Account,
    worker: async_sessionmaker[AsyncSession],
    import_id: str,
    **settings: Any,
) -> dict[str, Any]:
    """Save the choices (runs the dry run) and return the import once it is ready."""
    response = await client.put(f"/v1/imports/{import_id}", headers=owner.headers, json=settings)
    assert response.status_code == 200, response.text
    await drain(worker)
    done = await get(client, owner, import_id)
    assert done["status"] == "ready", done
    return done


async def run(
    client: httpx.AsyncClient,
    owner: Account,
    worker: async_sessionmaker[AsyncSession],
    import_id: str,
) -> dict[str, Any]:
    response = await client.post(f"/v1/imports/{import_id}/start", headers=owner.headers)
    assert response.status_code == 200, response.text
    await drain(worker)
    return await get(client, owner, import_id)


async def count(engine: AsyncEngine, sql: str, **params: Any) -> int:
    async with engine.connect() as db:
        return int((await db.execute(text(sql), params)).scalar_one())


def csv_bytes(rows: list[list[str]]) -> bytes:
    out = io.StringIO()
    import csv

    csv.writer(out).writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def test_hindi_and_hinglish_headers_are_recognised() -> None:
    headers = ["नाम", "मोबाइल नंबर", "ईमेल", "शहर", "ज़रूरत", "Lead Owner", "Lead Status", "Kampani"]
    assert detect("generic", "leads", headers) == {
        "नाम": "name",
        "मोबाइल नंबर": "phone",
        "ईमेल": "email",
        "शहर": "city",
        "ज़रूरत": "requirement",
        "Lead Owner": "owner",
        "Lead Status": "stage",
        "Kampani": "company",
    }
    # On a deal, "Name" is the deal's name and "Contact Id" the customer it belongs to.
    assert detect("zoho_crm", "deals", ["Name", "Contact Id", "Amount", "Stage"]) == {
        "Name": "deal_name",
        "Contact Id": "contact_external_id",
        "Amount": "amount",
        "Stage": "stage",
    }


async def test_large_csv_is_read_in_the_worker_and_imported_with_progress(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    rows = [["Naam", "Mobile No.", "Email", "Status", "Requirement", "Created On"]]
    for i in range(2500):
        rows.append(
            [
                f"Customer {i}",
                f"98{i:08d}",
                f"c{i}@example.in" if i % 2 else "",
                "Contacted" if i % 3 else "Junk Lead",
                "Cotton bales" if i % 5 else "",
                "05/03/2024",
            ]
        )
    rows.append(["No phone", "", "", "", "", ""])
    rows.append(["Bad phone", "12", "", "", "", ""])
    made = await upload(client, owner, csv_bytes(rows))
    assert made["status"] == "analysing"
    await drain(worker)
    detail = await get(client, owner, made["id"])
    assert detail["status"] == "mapping"
    part = detail["parts"][0]
    assert part["rows"] == 2502
    assert part["mapping"] == {
        "Naam": "name",
        "Mobile No.": "phone",
        "Email": "email",
        "Status": "stage",
        "Requirement": "requirement",
        "Created On": "created_at",
    }
    ready = await settle(client, owner, worker, made["id"], dedupe="merge")
    preview = ready["preview"][0]
    assert (preview["created"], preview["errors"]) == (2500, 2)
    stages = {s["value"]: s["target"] for s in preview["stages"]}
    assert stages == {"Contacted": "contacted", "Junk Lead": "lost"}
    # The dry run wrote nothing.
    assert await count(admin_engine, "SELECT count(*) FROM leads") == 0
    report = await client.get(f"/v1/imports/{made['id']}/issues", headers=owner.headers)
    reasons = {i["rowNumber"]: i["message"] for i in report.json() if i["severity"] == "error"}
    assert set(reasons) == {2502, 2503}
    assert "phone" in reasons[2502]
    done = await run(client, owner, worker, made["id"])
    assert done["status"] == "completed_with_errors"
    assert done["rowsDone"] == 2502
    assert done["counts"][0]["created"] == 2500
    assert (
        await count(admin_engine, "SELECT count(*) FROM leads WHERE source = 'csv_import'") == 2500
    )
    assert await count(admin_engine, "SELECT count(*) FROM leads WHERE stage = 'lost'") == 834
    assert (
        await count(
            admin_engine,
            # "05/03/2024" is that day in India, whatever the session's time zone.
            "SELECT count(*) FROM leads "
            "WHERE (created_at AT TIME ZONE 'Asia/Kolkata')::date = '2024-03-05' "
            "AND source_label = 'Imported from Spreadsheet / CSV / Excel'",
        )
        == 2500
    )
    errors = await client.get(f"/v1/imports/{made['id']}/errors", headers=owner.headers)
    assert errors.status_code == 200
    assert errors.headers["content-type"].startswith("text/csv")
    lines = errors.content.decode("utf-8-sig").splitlines()
    assert lines[0].startswith("Part,Row,Result,Why,Naam")
    assert len(lines) == 3
    history = (await client.get("/v1/imports", headers=owner.headers)).json()
    assert history[0]["id"] == made["id"] and history[0]["createdBy"] == "Owner"
    assert history[0]["canUndo"]


async def test_row_limit_is_clear(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    monkeypatch.setattr(reader, "MAX_ROWS", 10)
    rows = [["Name", "Phone"], *[[f"P{i}", f"98{i:08d}"] for i in range(11)]]
    made = await upload(client, owner, csv_bytes(rows))
    await drain(worker)
    failed = await get(client, owner, made["id"])
    assert failed["status"] == "failed"
    assert "more than 10 rows" in failed["error"]


async def test_saved_template_maps_the_next_file_and_duplicates_merge_or_skip(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    first = await upload(
        client,
        owner,
        csv_bytes([["Grahak", "Sampark Mobile"], ["Asha", "9811122334"]]),
        system="telecrm",
    )
    await drain(worker)
    detail = await get(client, owner, first["id"])
    # "Sampark Mobile" is not a known column: the admin maps it, and the mapping is kept.
    assert detail["parts"][0]["mapping"]["Sampark Mobile"] == ""
    await settle(
        client,
        owner,
        worker,
        first["id"],
        mappings=[{"Grahak": "name", "Sampark Mobile": "phone"}],
    )
    await run(client, owner, worker, first["id"])
    assert await count(admin_engine, "SELECT count(*) FROM contacts") == 1

    second = await upload(
        client,
        owner,
        csv_bytes(
            [
                ["Grahak", "Sampark Mobile", "Company"],
                ["", "+91 98111 22334", "Asha Textiles"],
                ["Ravi", "9822233445", ""],
            ]
        ),
        system="telecrm",
    )
    await drain(worker)
    detail = await get(client, owner, second["id"])
    assert detail["parts"][0]["mapping"] == {
        "Grahak": "name",
        "Sampark Mobile": "phone",
        "Company": "company",
    }
    # Skip: the known customer is left alone.
    ready = await settle(client, owner, worker, second["id"], dedupe="skip")
    assert (ready["preview"][0]["created"], ready["preview"][0]["skipped"]) == (1, 1)
    # Merge: the known customer gets the company Janus did not have, and joins their open lead.
    ready = await settle(client, owner, worker, second["id"], dedupe="merge")
    assert (ready["preview"][0]["created"], ready["preview"][0]["merged"]) == (1, 1)
    done = await run(client, owner, worker, second["id"])
    assert done["counts"][0]["merged"] == 1
    async with admin_engine.connect() as db:
        asha = (
            await db.execute(
                text("SELECT name, company FROM contacts WHERE phone_e164 = '+919811122334'")
            )
        ).one()
    assert tuple(asha) == ("Asha", "Asha Textiles")
    assert await count(admin_engine, "SELECT count(*) FROM leads") == 2
    assert await count(admin_engine, "SELECT count(*) FROM crm_activities WHERE kind = 'note'") == 1

    # Undo puts Asha's company back to empty, removes Ravi and the note.
    undone = await client.post(f"/v1/imports/{second['id']}/undo", headers=owner.headers)
    assert undone.status_code == 200, undone.text
    await drain(worker)
    after = await get(client, owner, second["id"])
    assert after["status"] == "undone"
    async with admin_engine.connect() as db:
        company = (
            await db.execute(
                text("SELECT company FROM contacts WHERE phone_e164 = '+919811122334'")
            )
        ).scalar_one()
    assert company == ""
    assert await count(admin_engine, "SELECT count(*) FROM contacts") == 1
    assert await count(admin_engine, "SELECT count(*) FROM crm_activities WHERE kind = 'note'") == 0
    assert await count(admin_engine, "SELECT count(*) FROM leads") == 1


async def test_a_row_joining_someone_by_another_name_says_whom_and_keeps_its_name(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    rows = [["Name", "Phone", "Company"], ["Asha", "9811122334", "Asha Textiles"]]
    first = await upload(client, owner, csv_bytes(rows))
    await drain(worker)
    await settle(client, owner, worker, first["id"])
    await run(client, owner, worker, first["id"])

    second = await upload(
        client,
        owner,
        csv_bytes(
            [
                ["Name", "Phone", "Company"],
                ["Anil Bansal", "+91 98111 22334", "Bansal Hosiery"],
                ["asha", "9811122334", "Asha Textiles"],
            ]
        ),
    )
    await drain(worker)
    ready = await settle(client, owner, worker, second["id"], dedupe="merge")
    assert ready["preview"][0]["merged"] == 2
    issues = (await client.get(f"/v1/imports/{second['id']}/issues", headers=owner.headers)).json()
    # Only the row under another name is flagged; the exact repeat merges quietly.
    assert [(i["rowNumber"], i["severity"]) for i in issues] == [(2, "warning")]
    assert issues[0]["message"] == (
        "Joins Asha (Asha Textiles) by phone, but the row says Anil Bansal, Bansal Hosiery; "
        "kept on the lead's note."
    )
    await run(client, owner, worker, second["id"])
    async with admin_engine.connect() as db:
        notes = (
            (await db.execute(text("SELECT description FROM crm_activities WHERE kind = 'note'")))
            .scalars()
            .all()
        )
        asha = (await db.execute(text("SELECT name, company FROM contacts"))).one()
    assert tuple(asha) == ("Asha", "Asha Textiles")
    assert any("Imported as Anil Bansal, Bansal Hosiery." in n for n in notes)

    # A customer file is held to the same rule.
    customers = await upload(
        client, owner, csv_bytes([["Name", "Phone"], ["Ravi", "9811122334"]]), obj="customers"
    )
    await drain(worker)
    await settle(client, owner, worker, customers["id"], dedupe="merge")
    issues = (
        await client.get(f"/v1/imports/{customers['id']}/issues", headers=owner.headers)
    ).json()
    assert [i["message"] for i in issues] == [
        "Joins Asha (Asha Textiles) by phone, but the row says Ravi; kept on the customer's note."
    ]


async def test_undo_keeps_what_the_team_worked_on(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    made = await upload(
        client,
        owner,
        csv_bytes([["Name", "Phone"], ["Asha", "9811122334"], ["Ravi", "9822233445"]]),
    )
    await drain(worker)
    await settle(client, owner, worker, made["id"])
    await run(client, owner, worker, made["id"])
    leads = (await client.get("/v1/leads", headers=owner.headers)).json()
    asha = next(lead for lead in leads if lead["contactName"] == "Asha")
    note = await client.post(
        f"/v1/leads/{asha['id']}/notes",
        headers=owner.headers,
        json={"body": "Called, wants samples"},
    )
    assert note.status_code in (200, 201), note.text
    await client.post(f"/v1/imports/{made['id']}/undo", headers=owner.headers)
    await drain(worker)
    after = await get(client, owner, made["id"])
    assert after["status"] == "undone"
    assert after["undo"]["kept"] >= 2  # Asha's lead and her contact
    assert await count(admin_engine, "SELECT count(*) FROM contacts") == 1
    assert await count(admin_engine, "SELECT count(*) FROM leads") == 1
    # Too late or twice: refused.
    again = await client.post(f"/v1/imports/{made['id']}/undo", headers=owner.headers)
    assert again.status_code == 409


async def test_tally_excel_companies_zoho_deals_and_notes(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    from openpyxl import Workbook

    owner = await signup(client, mailbox)
    book = Workbook()
    sheet = book.active
    sheet.append(["Mumbai Traders"])
    sheet.append(["List of Ledgers"])
    sheet.append([])
    sheet.append(
        [
            "Name of Ledger",
            "Under",
            "GSTIN/UIN",
            "State",
            "Contact Person",
            "Mobile No.",
            "Opening Balance",
        ]
    )
    sheet.append(
        [
            "Gupta & Sons",
            "Sundry Debtors",
            "27AAPFU0939F1ZV",
            "",
            "Rakesh Gupta",
            9811122334,
            "12,500 Dr",
        ]
    )
    sheet.append(["Shree Ganesh Traders", "Sundry Debtors", "BADGSTIN", "Gujarat", "", None, ""])
    data = io.BytesIO()
    book.save(data)
    made = await upload(
        client,
        owner,
        data.getvalue(),
        system="tally_ledgers",
        obj="companies",
        name="ledgers.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    await drain(worker)
    detail = await get(client, owner, made["id"])
    mapping = detail["parts"][0]["mapping"]
    assert mapping["Name of Ledger"] == "company" and mapping["GSTIN/UIN"] == "gstin"
    assert mapping["Mobile No."] == "phone" and mapping["Contact Person"] == "contact_person"
    ready = await settle(client, owner, worker, made["id"])
    assert ready["preview"][0]["created"] == 2 and ready["preview"][0]["warnings"] == 1
    await run(client, owner, worker, made["id"])
    async with admin_engine.connect() as db:
        accounts = (
            await db.execute(
                text("SELECT name, gstin, place_of_supply FROM crm_accounts ORDER BY id")
            )
        ).all()
    assert [tuple(a) for a in accounts] == [
        ("Gupta & Sons", "27AAPFU0939F1ZV", "Maharashtra (27)"),
        ("Shree Ganesh Traders", None, "Gujarat (24)"),
    ]
    assert (
        await count(admin_engine, "SELECT count(*) FROM contacts WHERE name = 'Rakesh Gupta'") == 1
    )

    # Zoho deals export, linked to customers by Zoho's record id.
    contacts = await upload(
        client,
        owner,
        csv_bytes(
            [
                ["Record Id", "First Name", "Last Name", "Email", "Account Name"],
                ["zc1", "Rakesh", "Gupta", "rakesh@gupta.in", "Gupta & Sons"],
            ]
        ),
        system="zoho_crm",
        obj="customers",
        name="Contacts.csv",
    )
    await drain(worker)
    await settle(client, owner, worker, contacts["id"])
    await run(client, owner, worker, contacts["id"])
    deals = await upload(
        client,
        owner,
        csv_bytes(
            [
                ["Record Id", "Deal Name", "Amount", "Stage", "Contact Name.id", "Closing Date"],
                ["zd1", "Annual cotton supply", "₹1,20,000", "Closed Won", "zc1", "31/03/2025"],
                ["zd2", "Second order", "2.5L", "Needs Analysis", "zc1", ""],
                ["zd3", "Orphan", "100", "Qualification", "nobody", ""],
            ]
        ),
        system="zoho_crm",
        obj="deals",
        name="Deals.csv",
    )
    await drain(worker)
    ready = await settle(
        client, owner, worker, deals["id"], stageMap={"deals": {"needs analysis": "qualified"}}
    )
    stages = {s["value"]: s["target"] for s in ready["preview"][0]["stages"]}
    assert stages["Closed Won"] == "won" and stages["Needs Analysis"] == "qualified"
    done = await run(client, owner, worker, deals["id"])
    # The orphan names no customer Janus knows and nothing else to find one by.
    assert done["counts"][0]["created"] == 2 and done["counts"][0]["errors"] == 1
    async with admin_engine.connect() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT d.name, d.amount, d.stage, c.email FROM deals d "
                    "JOIN leads l ON l.id = d.lead_id JOIN contacts c ON "
                    "c.id = l.contact_id ORDER BY d.id"
                )
            )
        ).all()
    assert [(r[0], int(r[1]), r[2], r[3]) for r in rows] == [
        ("Annual cotton supply", 120000, "won", "rakesh@gupta.in"),
        ("Second order", 250000, "qualified", "rakesh@gupta.in"),
    ]
    notes = await upload(
        client,
        owner,
        csv_bytes(
            [
                ["Id", "Note Title", "Note Content", "Parent Id"],
                ["zn1", "Visit", "Met at Surat office", "zd1"],
            ]
        ),
        system="zoho_crm",
        obj="activities",
        name="Notes.csv",
    )
    await drain(worker)
    await settle(
        client,
        owner,
        worker,
        notes["id"],
        mappings=[
            {
                "Id": "external_id",
                "Note Title": "subject",
                "Note Content": "body",
                "Parent Id": "related_external_id",
            }
        ],
    )
    await run(client, owner, worker, notes["id"])
    assert (
        await count(
            admin_engine,
            "SELECT count(*) FROM crm_activities"
            " WHERE kind = 'note' AND description LIKE '%Surat%'",
        )
        == 1
    )


async def test_only_admins_import_and_one_company_never_sees_another(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    other = await signup(client, mailbox, "other@example.com")
    made = await upload(client, owner, csv_bytes([["Name", "Phone"], ["Asha", "9811122334"]]))
    hidden = await client.get(f"/v1/imports/{made['id']}", headers=other.headers)
    assert hidden.status_code == 404
    assert (await client.get("/v1/imports", headers=other.headers)).json() == []
    unverified = await signup(client, mailbox, "late@example.com", verify=False)
    refused = await client.get("/v1/imports", headers=unverified.headers)
    assert refused.status_code == 403
