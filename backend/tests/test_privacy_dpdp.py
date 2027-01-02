# ruff: noqa: F811  (shared fixtures are imported, then used by name)
"""DPDP Act 2023: the consent log stops sends after a withdrawal; erasure anonymises a person but
keeps their GST invoices; an access export holds what Janus has about them; one company never sees
another's requests or people; the public form counts a request only after email confirmation, and
is rate-limited."""

import asyncio
import itertools
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.core.config import get_settings
from janus_api.crm import attachments
from janus_api.privacy import public
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_customer_chats import number  # noqa: F401
from tests.test_sequences import Kit, kit  # noqa: F401
from tests.test_sequences_runner import _drain, _outbound

_keys = itertools.count(1)


async def _sql(engine: AsyncEngine, statement: str, **values: object) -> Any:
    async with engine.begin() as db:
        result = await db.execute(text(statement), values)
        return result.first() if result.returns_rows else None


async def _lead(
    client: httpx.AsyncClient, owner: Account, name: str, phone: str, email: str
) -> dict[str, Any]:
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": f"p-{next(_keys)}"},
        json={"name": name, "phone": phone, "email": email, "skipDuplicateCheck": True},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def _contact_id(engine: AsyncEngine, lead_id: str) -> int:
    row = await _sql(engine, "SELECT contact_id FROM leads WHERE id = :l", l=int(lead_id))
    return int(row[0])


async def _request(
    client: httpx.AsyncClient, owner: Account, kind: str, contact_id: int, **extra: Any
) -> dict[str, Any]:
    made = await client.post(
        "/v1/privacy/requests",
        headers=owner.headers,
        json={
            "kind": kind,
            "requesterName": "Asha Rao",
            "requesterEmail": "asha@example.in",
            "contactId": str(contact_id),
            **extra,
        },
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


# ── Consent withdrawal stops sends ───────────────────────────────────────────────────────────


async def test_consent_withdrawal_blocks_sequence_sends(kit: Kit) -> None:
    template = await kit.template("follow_up", body="Hi {{1}}, any update?")
    steps = [
        {
            "kind": "whatsapp",
            "templateId": template,
            "config": {"text": "", "parameters": ["contact.first_name"]},
        }
    ]
    seq = await kit.sequence(steps)
    lead = await kit.lead("Ravi Kumar", "9800004001")
    contact = int(
        (await kit.sql("SELECT contact_id FROM leads WHERE id = :l", l=int(lead["id"])))[0]
    )
    await kit.enroll(seq["id"], lead["id"])
    # Withdrawn after enrolment, written straight into the log: the send step itself refuses.
    await kit.sql(
        "INSERT INTO crm_consent_events (tenant_id, contact_id, purpose, action, source) "
        "VALUES (:t, :c, 'whatsapp', 'withdrawn', 'manual')",
        t=kit.owner.tenant_id,
        c=contact,
    )
    await _drain(kit)
    assert await _outbound(kit) == []

    # Recorded through Business → Privacy, the contact's opt-in follows and sequences stop.
    second = await kit.lead("Meera Shah", "9800004002")
    second_contact = int(
        (await kit.sql("SELECT contact_id FROM leads WHERE id = :l", l=int(second["id"])))[0]
    )
    seq2 = await kit.sequence(steps, name="Second drip")
    await kit.enroll(seq2["id"], second["id"])
    done = await kit.client.post(
        f"/v1/privacy/people/{second_contact}/consent",
        headers=kit.owner.headers,
        json={"purpose": "whatsapp", "action": "withdrawn", "note": "Asked on a call"},
    )
    assert done.status_code == 201, done.text
    assert done.json()["state"]["whatsapp"]["action"] == "withdrawn"
    flags = await kit.sql("SELECT whatsapp_opt_in FROM contacts WHERE id = :c", c=second_contact)
    assert flags[0] is False
    people = await kit.people(seq2["id"])
    assert people[0]["status"] == "stopped"
    await _drain(kit)
    assert await _outbound(kit) == []

    # A new enrolment skips them with the reason, even if someone sets the old flag again.
    await kit.sql("UPDATE contacts SET whatsapp_opt_in = true WHERE id = :c", c=second_contact)
    seq3 = await kit.sequence(steps, name="Third drip")
    added = await kit.enroll(seq3["id"], second["id"])
    assert added["added"] == []
    assert added["skipped"][0]["reason"] == "consent_withdrawn"

    # Consent given again lets sends go.
    again = await kit.client.post(
        f"/v1/privacy/people/{second_contact}/consent",
        headers=kit.owner.headers,
        json={"purpose": "whatsapp", "action": "granted", "source": "manual"},
    )
    assert again.status_code == 201
    added = await kit.enroll(seq3["id"], second["id"])
    assert len(added["added"]) == 1
    history = (
        await kit.client.get(
            f"/v1/privacy/people/{second_contact}/consent", headers=kit.owner.headers
        )
    ).json()["history"]
    assert [h["action"] for h in history] == ["granted", "withdrawn"]
    assert history[0]["noticeVersion"] == "v1"


async def test_the_existing_consent_screen_and_unsubscribe_write_the_log(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    from janus_api.channels.unsubscribe import generate_unsubscribe_token

    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Kiran Das", "9800004101", "kiran@example.in")
    contact = await _contact_id(admin_engine, lead["id"])
    given = await client.patch(
        f"/v1/contacts/{contact}/consent",
        headers=owner.headers,
        json={"whatsappOptIn": True, "emailOptIn": True, "consentSource": "Signed order form"},
    )
    assert given.status_code == 200, given.text
    token = generate_unsubscribe_token(owner.tenant_id, contact, "email")
    gone = await client.post(f"/v1/unsubscribe/{token}")
    assert gone.status_code in (200, 204), gone.text
    history = (
        await client.get(f"/v1/privacy/people/{contact}/consent", headers=owner.headers)
    ).json()
    state = history["state"]
    assert state["whatsapp"]["action"] == "granted"
    assert state["whatsapp"]["note"] == "Signed order form"
    assert state["marketing_email"]["action"] == "withdrawn"
    assert state["marketing_email"]["source"] == "email_unsubscribe"


# ── Erasure ──────────────────────────────────────────────────────────────────────────────────


async def test_erasure_anonymises_the_person_but_keeps_invoices(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Asha Rao", "9800004201", "asha@example.in")
    contact = await _contact_id(admin_engine, lead["id"])
    note = await client.post(
        f"/v1/contacts/{contact}/notes", headers=owner.headers, json={"body": "Lives in Pune"}
    )
    assert note.status_code in (200, 201), note.text
    await _sql(
        admin_engine,
        "UPDATE leads SET requirement = 'Needs 40 chairs for her home office' WHERE id = :l",
        l=int(lead["id"]),
    )
    await _sql(
        admin_engine,
        "INSERT INTO finance_invoices (tenant_id, number, customer, invoice_date, due_date, "
        "same_state, taxable_paise, cgst_paise, sgst_paise, igst_paise, total_paise, "
        "created_by, created_by_name, idempotency_key, contact_id, customer_company) "
        "VALUES (:t, 'INV-1', 'Asha Rao', current_date, current_date, true, "
        "10000, 900, 900, 0, 11800, :u, 'Owner', 'inv-1', :c, '')",
        t=owner.tenant_id,
        u=owner.user_id,
        c=contact,
    )
    request = await _request(client, owner, "erasure", contact)
    rid = request["id"]
    # Not verified yet: nothing is shown or changed.
    blocked = await client.get(f"/v1/privacy/requests/{rid}/erasure-preview", headers=owner.headers)
    assert blocked.status_code == 409
    verified = await client.patch(
        f"/v1/privacy/requests/{rid}", headers=owner.headers, json={"verified": True}
    )
    assert verified.json()["verification"] == "manually_verified"

    preview = await client.get(f"/v1/privacy/requests/{rid}/erasure-preview", headers=owner.headers)
    assert preview.status_code == 200, preview.text
    items = {i["key"]: i for i in preview.json()["items"]}
    assert items["invoices"]["action"] == "retain" and items["invoices"]["count"] == 1
    assert "CGST" in items["invoices"]["reason"]
    assert items["activities"]["count"] == 1
    assert preview.json()["retainedInvoices"] == ["INV-1"]
    # The preview changed nothing.
    still = await _sql(admin_engine, "SELECT name, email FROM contacts WHERE id = :c", c=contact)
    assert still[0] == "Asha Rao"

    wrong = await client.post(
        f"/v1/privacy/requests/{rid}/erase", headers=owner.headers, json={"confirm": "yes"}
    )
    assert wrong.status_code == 422
    done = await client.post(
        f"/v1/privacy/requests/{rid}/erase", headers=owner.headers, json={"confirm": "ERASE"}
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"
    assert done.json()["erasure"]["retainedInvoices"] == ["INV-1"]

    person = await _sql(
        admin_engine,
        "SELECT name, email, phone_e164, do_not_contact, erased_at FROM contacts WHERE id = :c",
        c=contact,
    )
    assert person[0] == f"Erased person {contact}"
    assert person[1] is None and person[2] is None and person[3] is True and person[4]
    assert (
        await _sql(admin_engine, "SELECT requirement FROM leads WHERE id = :l", l=int(lead["id"]))
    )[0] == ""
    note_row = await _sql(
        admin_engine,
        "SELECT subject, description FROM crm_activities WHERE contact_id = :c",
        c=contact,
    )
    assert note_row[0] == "[erased]" and note_row[1] == ""
    invoice = await _sql(
        admin_engine, "SELECT customer, total_paise FROM finance_invoices WHERE number = 'INV-1'"
    )
    assert invoice[0] == "Asha Rao" and invoice[1] == 11800
    withdrawn = await _sql(
        admin_engine,
        "SELECT count(*) FROM crm_consent_events WHERE contact_id = :c AND action = 'withdrawn'",
        c=contact,
    )
    # Every purpose: marketing email, WhatsApp, calls, SMS and call recording.
    assert withdrawn[0] == 5
    audit = await _sql(
        admin_engine,
        "SELECT details FROM audit_log WHERE action = 'privacy.person_erased' AND tenant_id = :t",
        t=owner.tenant_id,
    )
    assert audit[0]["invoices_kept"] == 1 and audit[0]["contact_id"] == contact
    again = await client.post(
        f"/v1/privacy/requests/{rid}/erase", headers=owner.headers, json={"confirm": "ERASE"}
    )
    assert again.status_code == 409


async def test_erasure_takes_the_person_off_their_support_tickets(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Meera Shahqa", "9800004601", "meera@example.in")
    contact = await _contact_id(admin_engine, lead["id"])
    await _lead(client, owner, "Ravi Kumarqa", "9800004602", "ravi@example.in")

    async def ticket(key: str, customer: str, subject: str, description: str) -> dict[str, Any]:
        made = await client.post(
            "/v1/support/tickets",
            headers=owner.headers,
            json={
                "external_key": key,
                "customer": customer,
                "subject": subject,
                "description": description,
                "priority": "high",
            },
        )
        assert made.status_code == 201, made.text
        return dict(made.json())

    linked = await ticket("s-1", "Meera Shahqa", "Meera cannot log in", "Call 98000 04601")
    assert linked["contact_id"] == str(contact)
    await client.post(
        "/v1/support/tickets/s-1/assign",
        headers=owner.headers,
        json={"assignee": str(owner.user_id)},
    )
    replied = await client.post(
        "/v1/support/tickets/s-1/replies",
        headers={**owner.headers, "Idempotency-Key": "reply-to-meera"},
        json={"text": "Hello Meera Shahqa, a new link is coming", "via": "phone"},
    )
    assert replied.status_code == 201, replied.text
    resolved = await client.post(
        "/v1/support/tickets/s-1/resolve",
        headers=owner.headers,
        json={"reason": "Reset sent to meera@example.in"},
    )
    assert resolved.status_code == 200, resolved.text
    # One on file from before tickets were linked: only its text names her.
    await ticket("s-2", "MEERA SHAHQA", "Refund for the chair order", "My address is Pune")
    await _sql(
        admin_engine, "UPDATE support_tickets SET contact_id = NULL WHERE external_key = 's-2'"
    )
    await ticket("s-3", "Ravi Kumarqa", "Ravi wants a GST bill", "Same as last time")
    # Another company's Meera Shahqa is not this one.
    other = await signup(client, mailbox, "other@example.com")
    theirs = await client.post(
        "/v1/support/tickets",
        headers=other.headers,
        json={
            "external_key": "o-1",
            "customer": "Meera Shahqa",
            "subject": "Hello there",
            "priority": "low",
        },
    )
    assert theirs.status_code == 201, theirs.text

    rid = (
        await _request(
            client, owner, "erasure", contact, verified=True, requesterEmail="meera@example.in"
        )
    )["id"]
    preview = await client.get(f"/v1/privacy/requests/{rid}/erasure-preview", headers=owner.headers)
    items = {i["key"]: i for i in preview.json()["items"]}
    assert items["support_tickets"]["count"] == 2
    done = await client.post(
        f"/v1/privacy/requests/{rid}/erase", headers=owner.headers, json={"confirm": "ERASE"}
    )
    assert done.status_code == 200 and done.json()["status"] == "completed", done.text

    listed = await client.get("/v1/support/tickets", headers=owner.headers)
    rows = {t["external_key"]: t for t in listed.json()}
    assert rows["s-1"]["customer"] is None and rows["s-2"]["customer"] is None
    assert rows["s-1"]["subject"] == "[erased] cannot log in"
    assert rows["s-1"]["description"] == rows["s-2"]["description"] == "[erased]"
    assert rows["s-1"]["resolution"] == "Reset sent to [erased]"
    assert rows["s-2"]["subject"] == "Refund for the chair order"
    assert rows["s-1"]["number"] == "#1001" and rows["s-1"]["status"] == "resolved"
    # Nothing finds her any more; the other customer and the other company keep theirs.
    for q in ("shahqa", "meera"):
        found = await client.get(f"/v1/support/tickets?q={q}", headers=owner.headers)
        assert found.json() == [] and found.headers["X-Total-Count"] == "0"
    assert rows["s-3"]["customer"] == "Ravi Kumarqa"
    assert rows["s-3"]["description"] == "Same as last time"
    assert [
        t["external_key"]
        for t in (await client.get("/v1/support/tickets?q=ravi", headers=owner.headers)).json()
    ] == ["s-3"]
    kept = await client.get("/v1/support/tickets?q=shahqa", headers=other.headers)
    assert [t["customer"] for t in kept.json()] == ["Meera Shahqa"]


async def test_erasure_reaches_a_task_filed_on_a_lead_that_was_since_deleted(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    first = await _lead(client, owner, "Asha Rao", "9800004301", "asha@example.in")
    second = await _lead(client, owner, "Asha Rao", "9800004301", "asha@example.in")
    contact = await _contact_id(admin_engine, second["id"])
    task = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "task",
            "subject": "Call Asha about her loan",
            "description": "Home: 12 MG Road",
            "leadId": first["id"],
        },
    )
    assert task.status_code == 201 and task.json()["contactId"] is None, task.text
    gone = await client.delete(f"/v1/leads/{first['id']}", headers=owner.headers)
    assert gone.status_code == 204, gone.text
    # Withdrawn with the lead, still on the customer, and not on any list of theirs.
    row = await _sql(
        admin_engine,
        "SELECT contact_id, deleted_at IS NOT NULL FROM crm_activities WHERE id = :a",
        a=int(task.json()["id"]),
    )
    assert tuple(row) == (contact, True)
    for bucket in ("open", "withdrawn"):
        listed = await client.get(
            "/v1/activities",
            headers=owner.headers,
            params={"bucket": bucket, "contact_id": contact},
        )
        assert listed.status_code == 200, listed.text
        assert task.json()["id"] not in {a["id"] for a in listed.json()}

    request = await _request(client, owner, "erasure", contact, verified=True)
    done = await client.post(
        f"/v1/privacy/requests/{request['id']}/erase",
        headers=owner.headers,
        json={"confirm": "ERASE"},
    )
    assert done.status_code == 200, done.text
    row = await _sql(
        admin_engine,
        "SELECT subject, description FROM crm_activities WHERE id = :a",
        a=int(task.json()["id"]),
    )
    assert tuple(row) == ("[erased]", "")


async def test_erasure_says_when_storage_has_not_removed_a_file_yet(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(attachments, "UPLOAD_DIR", str(tmp_path))
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Asha Rao", "9800004401", "asha@example.in")
    contact = await _contact_id(admin_engine, lead["id"])
    sent = await client.post(
        f"/v1/attachments/contact/{contact}",
        headers=owner.headers,
        files={"file": ("pan-copy.txt", b"x", "text/plain")},
    )
    assert sent.status_code == 201, sent.text
    [path] = list(tmp_path.rglob("pan-copy.txt"))
    request = await _request(client, owner, "erasure", contact, verified=True)
    path.parent.chmod(0o500)  # Storage turns read-only.
    try:
        done = await client.post(
            f"/v1/privacy/requests/{request['id']}/erase",
            headers=owner.headers,
            json={"confirm": "ERASE"},
        )
    finally:
        path.parent.chmod(0o700)
    assert done.status_code == 200, done.text
    assert done.json()["erasure"]["filesNotRemovedYet"] == 1
    assert "1 stored file(s) could not be removed yet" in done.json()["resolution"]
    queued = await _sql(
        admin_engine,
        "SELECT count(*) FROM stored_file_removals WHERE tenant_id = :t",
        t=owner.tenant_id,
    )
    assert path.exists() and queued[0] == 1


# ── Access export ────────────────────────────────────────────────────────────────────────────


async def test_access_export_holds_what_janus_has_about_the_person(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Vikram Iyer", "9800004301", "vikram@example.in")
    contact = await _contact_id(admin_engine, lead["id"])
    noted = await client.post(
        f"/v1/contacts/{contact}/notes", headers=owner.headers, json={"body": "Prefers mornings"}
    )
    assert noted.status_code == 201, noted.text
    await client.post(
        f"/v1/privacy/people/{contact}/consent",
        headers=owner.headers,
        json={"purpose": "calls", "action": "granted"},
    )
    ticket = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={
            "external_key": "v-1",
            "customer": "Vikram Iyer",
            "subject": "Bill is wrong",
            "priority": "low",
        },
    )
    assert ticket.status_code == 201, ticket.text
    rid = (
        await _request(
            client,
            owner,
            "access",
            contact,
            requesterName="Vikram Iyer",
            requesterEmail="vikram@example.in",
        )
    )["id"]
    early = await client.get(f"/v1/privacy/requests/{rid}/export", headers=owner.headers)
    assert early.status_code == 409
    await client.patch(
        f"/v1/privacy/requests/{rid}", headers=owner.headers, json={"verified": True}
    )
    got = await client.get(f"/v1/privacy/requests/{rid}/export", headers=owner.headers)
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["company"] == "Mumbai Traders" and body["reference"].startswith("DPR-")
    data = body["data"]
    assert data["person"]["email"] == "vikram@example.in"
    assert data["person"]["phone"] == "+919800004301"
    assert [a["description"] for a in data["activities"]] == ["Prefers mornings"]
    assert len(data["leads"]) == 1
    assert data["consentHistory"][0]["purpose"] == "calls"
    assert [(t["number"], t["subject"], t["customer"]) for t in data["supportTickets"]] == [
        ("#1001", "Bill is wrong", "Vikram Iyer")
    ]
    for key in ("messages", "calls", "activities", "invoices", "bookings", "deals"):
        assert isinstance(data[key], list)
    detail = (await client.get(f"/v1/privacy/requests/{rid}", headers=owner.headers)).json()
    assert any("downloaded the data export" in n["text"] for n in detail["notes"])


async def test_a_customer_who_is_not_the_person_asking_is_linked_only_with_a_reason(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    kavya = await _lead(client, owner, "Kavya Rao", "9800004311", "kavya@example.in")
    rajesh = await _lead(client, owner, "Rajesh Gupta", "9800004312", "rajesh@example.in")
    other = await _contact_id(admin_engine, kavya["id"])
    same = await _contact_id(admin_engine, rajesh["id"])
    asker = {"requesterName": "Rajesh Gupta", "requesterEmail": "rajesh@example.in"}

    # Logged with someone else picked: refused, saying what differs.
    wrong = await client.post(
        "/v1/privacy/requests",
        headers=owner.headers,
        json={"kind": "access", **asker, "contactId": str(other)},
    )
    assert wrong.status_code == 409, wrong.text
    assert wrong.json()["error"]["code"] == "link_mismatch"
    assert "the name and email differ" in wrong.json()["error"]["message"]
    rid = (await _request(client, owner, "access", same, **asker))["id"]

    # Re-linked to someone else: refused without a reason, recorded with one.
    path = f"/v1/privacy/requests/{rid}"
    refused = await client.patch(path, headers=owner.headers, json={"contactId": str(other)})
    assert refused.status_code == 409, refused.text
    detail = (await client.get(path, headers=owner.headers)).json()
    assert detail["person"]["id"] == str(same)
    linked = await client.patch(
        path,
        headers=owner.headers,
        json={"contactId": str(other), "linkReason": "Kavya is his wife; she wrote for him."},
    )
    assert linked.status_code == 200, linked.text
    detail = (await client.get(path, headers=owner.headers)).json()
    assert detail["person"]["id"] == str(other)
    assert any(
        "although the name and email differ: Kavya is his wife" in n["text"]
        for n in detail["notes"]
    )
    # The person asking, by email or phone: linked with no question.
    back = await client.patch(path, headers=owner.headers, json={"contactId": str(same)})
    assert back.status_code == 200, back.text


async def test_a_phone_alone_suggests_a_customer_but_never_links_one(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Meena Shah", "9800004321", "meena@example.in")
    contact = await _contact_id(admin_engine, lead["id"])
    saved = await client.put(
        "/v1/privacy/settings",
        headers=owner.headers,
        json={
            "publicEnabled": True,
            "grievanceName": "Priya Menon",
            "grievanceEmail": "grievance@mumbaitraders.in",
        },
    )
    key = saved.json()["publicUrl"].rsplit("/", 1)[1]
    sent = await client.post(
        f"/v1/public/privacy/{key}",
        json={
            "kind": "access",
            "name": "Meena Shah",
            "email": "someone.else@example.in",
            "phone": "+91 98000 04321",
        },
    )
    assert sent.status_code == 202, sent.text
    token = _verify_token(mailbox, "someone.else@example.in")
    assert (await client.post(f"/v1/public/privacy/verify/{token}")).status_code == 200

    rid = (await client.get("/v1/privacy/requests", headers=owner.headers)).json()[0]["id"]
    path = f"/v1/privacy/requests/{rid}"
    detail = (await client.get(path, headers=owner.headers)).json()
    assert detail["person"] is None and detail["suggestion"]["id"] == str(contact)
    assert (await client.get(f"{path}/export", headers=owner.headers)).status_code != 200
    refused = await client.patch(path, headers=owner.headers, json={"contactId": str(contact)})
    assert refused.status_code == 409 and "the email differs" in refused.text
    linked = await client.patch(
        path,
        headers=owner.headers,
        json={"contactId": str(contact), "linkReason": "She called from the number on record."},
    )
    assert linked.status_code == 200, linked.text
    notes = (await client.get(path, headers=owner.headers)).json()["notes"]
    assert any("although the email differs" in n["text"] for n in notes)


# ── Tenant isolation and permissions ─────────────────────────────────────────────────────────


async def test_one_company_never_sees_anothers_requests_or_people(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    first = await signup(client, mailbox)
    lead = await _lead(client, first, "Neha Jain", "9800004401", "neha@example.in")
    contact = await _contact_id(admin_engine, lead["id"])
    rid = (
        await _request(
            client, first, "erasure", contact, verified=True, requesterEmail="neha@example.in"
        )
    )["id"]
    other = await signup(client, mailbox, "other@example.com")

    assert (await client.get("/v1/privacy/requests?view=all", headers=other.headers)).json() == []
    for path in (
        f"/v1/privacy/requests/{rid}",
        f"/v1/privacy/requests/{rid}/export",
        f"/v1/privacy/requests/{rid}/erasure-preview",
        f"/v1/privacy/people/{contact}/consent",
    ):
        assert (await client.get(path, headers=other.headers)).status_code == 404, path
    erase = await client.post(
        f"/v1/privacy/requests/{rid}/erase", headers=other.headers, json={"confirm": "ERASE"}
    )
    assert erase.status_code == 404
    # Linking another company's customer to a request is refused too.
    own = await client.post(
        "/v1/privacy/requests",
        headers=other.headers,
        json={"kind": "access", "requesterName": "X", "contactId": str(contact)},
    )
    assert own.status_code == 404
    assert (await client.get("/v1/privacy/people?q=Neha", headers=other.headers)).json() == []
    assert (await client.get("/v1/privacy/summary", headers=other.headers)).json()["open"] == 0
    assert (await client.get("/v1/privacy/summary", headers=first.headers)).json()["open"] == 1

    # Someone without Business settings cannot open any of it.
    rep = await accept_new(client, await invite(client, mailbox, first, "rep@example.com"))
    assert (await client.get("/v1/privacy/requests", headers=rep)).status_code == 403
    assert (await client.get("/v1/privacy/settings", headers=rep)).status_code == 403


# ── The public form ──────────────────────────────────────────────────────────────────────────


def _verify_token(mailbox: Mailbox, address: str) -> str:
    for to, _, body in reversed(mailbox.messages):
        if to == address:
            found = re.search(r"/privacy/verify/([A-Za-z0-9_-]+)", body)
            if found:
                return found.group(1)
    raise AssertionError(f"No confirmation email for {address}")


async def test_public_form_counts_a_request_only_once_the_email_is_confirmed(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner, "Farah Khan", "9800004501", "farah@example.in")
    contact = await _contact_id(admin_engine, lead["id"])
    refused = await client.put(
        "/v1/privacy/settings", headers=owner.headers, json={"publicEnabled": True}
    )
    assert refused.status_code == 422
    saved = await client.put(
        "/v1/privacy/settings",
        headers=owner.headers,
        json={
            "publicEnabled": True,
            "grievanceName": "Priya Menon",
            "grievanceEmail": "grievance@mumbaitraders.in",
            "dueDays": 15,
        },
    )
    assert saved.status_code == 200, saved.text
    key = saved.json()["publicUrl"].rsplit("/", 1)[1]

    form = await client.get(f"/v1/public/privacy/{key}")
    assert form.status_code == 200
    assert form.json()["grievanceName"] == "Priya Menon"
    assert form.json()["company"] == "Mumbai Traders"
    assert (await client.get("/v1/public/privacy/not-a-real-form-key-x")).status_code == 404

    sent = await client.post(
        f"/v1/public/privacy/{key}",
        json={"kind": "access", "name": "Farah Khan", "email": "Farah@Example.in"},
    )
    assert sent.status_code == 202, sent.text
    # Waiting for confirmation: not in the active list, no due date yet.
    active = (await client.get("/v1/privacy/requests", headers=owner.headers)).json()
    assert active == []
    waiting = (
        await client.get("/v1/privacy/requests?view=unverified", headers=owner.headers)
    ).json()
    assert len(waiting) == 1 and waiting[0]["dueOn"] is None
    # It cannot be worked on until verified.
    early = await client.patch(
        f"/v1/privacy/requests/{waiting[0]['id']}",
        headers=owner.headers,
        json={"status": "in_progress"},
    )
    assert early.status_code == 409

    assert any(
        to == "farah@example.in" and "You asked Mumbai Traders for a copy of your data" in body
        for to, _, body in mailbox.messages
    )
    token = _verify_token(mailbox, "farah@example.in")
    assert (await client.post("/v1/public/privacy/verify/" + "x" * 40)).status_code == 404
    confirmed = await client.post(f"/v1/public/privacy/verify/{token}")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["company"] == "Mumbai Traders"
    again = await client.post(f"/v1/public/privacy/verify/{token}")
    assert again.status_code == 200
    active = (await client.get("/v1/privacy/requests", headers=owner.headers)).json()
    assert len(active) == 1
    assert active[0]["verification"] == "email_verified" and active[0]["dueOn"]
    assert active[0]["person"]["id"] == str(contact)

    # A hidden field filled in (a bot) is answered as sent but nothing is stored.
    bot = await client.post(
        f"/v1/public/privacy/{key}",
        json={"kind": "erasure", "name": "Bot", "email": "bot@example.in", "website": "x"},
    )
    assert bot.status_code == 202
    count = await _sql(admin_engine, "SELECT count(*) FROM privacy_requests")
    assert count[0] == 1

    async def ask(email: str, visitor: str | None = None) -> int:
        sent = await client.post(
            f"/v1/public/privacy/{key}",
            headers={"X-Janus-Client-IP": visitor} if visitor else {},
            json={"kind": "grievance", "name": "Visitor", "email": email},
        )
        return sent.status_code

    # Through the web app every visitor arrives from its address: one visitor's requests do not
    # refuse another's, but one email address is written to at most five times an hour.
    assert [await ask(f"visitor{i}@example.in") for i in range(6)] == [202] * 6
    assert [await ask("same@example.in") for _ in range(6)] == [202] * 5 + [429]
    # A visitor's own address, named by a trusted proxy, is limited to five an hour.
    monkeypatch.setattr(get_settings(), "trusted_proxies", ["127.0.0.0/8"])
    sent = [await ask(f"one{i}@example.in", "198.51.100.7") for i in range(6)]
    assert sent == [202] * 5 + [429]
    assert await ask("two@example.in", "198.51.100.8") == 202

    # Switched off, the form is gone.
    await client.put("/v1/privacy/settings", headers=owner.headers, json={"publicEnabled": False})
    assert (await client.get(f"/v1/public/privacy/{key}")).status_code == 404


async def test_public_form_limits_hold_for_simultaneous_sends(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await signup(client, mailbox)
    saved = await client.put(
        "/v1/privacy/settings",
        headers=owner.headers,
        json={
            "publicEnabled": True,
            "grievanceName": "Priya Menon",
            "grievanceEmail": "grievance@mumbaitraders.in",
            "dueDays": 15,
        },
    )
    assert saved.status_code == 200, saved.text
    key = saved.json()["publicUrl"].rsplit("/", 1)[1]

    async def ask(email: str, visitor: str | None = None) -> httpx.Response:
        return await client.post(
            f"/v1/public/privacy/{key}",
            headers={"X-Janus-Client-IP": visitor} if visitor else {},
            json={"kind": "grievance", "name": "Visitor", "email": email},
        )

    async def stored(where: str) -> int:
        row = await _sql(admin_engine, f"SELECT count(*) FROM privacy_requests WHERE {where}")
        return int(row[0])

    # Twelve at once for one address: five pass, the rest are refused alike, five emails go.
    sent = await asyncio.gather(*(ask("burst@example.in") for _ in range(12)))
    assert sorted(r.status_code for r in sent) == [202] * 5 + [429] * 7
    assert len({r.text for r in sent if r.status_code == 429}) == 1
    assert await stored("requester_email = 'burst@example.in'") == 5
    assert sum(1 for to, _, _ in mailbox.messages if to == "burst@example.in") == 5

    # Different visitors at once are not refused for one another.
    sent = await asyncio.gather(*(ask(f"crowd{i}@example.in") for i in range(8)))
    assert [r.status_code for r in sent] == [202] * 8

    # One visitor's network address, named by a trusted proxy, holds at five at once too.
    monkeypatch.setattr(get_settings(), "trusted_proxies", ["127.0.0.0/8"])
    sent = await asyncio.gather(*(ask(f"net{i}@example.in", "198.51.100.9") for i in range(9)))
    assert sorted(r.status_code for r in sent) == [202] * 5 + [429] * 4

    # And the company's daily total: 5 + 8 + 5 stored, room for two more.
    monkeypatch.setattr(public, "PER_COMPANY_DAY", 20)
    sent = await asyncio.gather(*(ask(f"late{i}@example.in") for i in range(6)))
    assert sorted(r.status_code for r in sent) == [202] * 2 + [429] * 4
    assert await stored("requester_email LIKE 'late%'") == 2
    assert await stored("channel = 'public_form'") == 20


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"whatsapp_consent": "Yes"}, ["whatsapp"]),
        ({"Email Consent": "true", "sms_opt_in": "on"}, ["marketing_email", "sms"]),
        ({"consent": "I agree"}, ["marketing_email", "whatsapp"]),
        ({"whatsapp_consent": "no", "consent": ""}, []),
    ],
)
def test_form_consent_ticks_are_read_only_when_explicit(
    payload: dict[str, str], expected: list[str]
) -> None:
    from janus_api.privacy.consent import purposes_in

    assert purposes_in(payload) == expected


async def test_erasure_takes_the_customer_off_their_quote_link_copies_and_history(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    from tests.test_crm_quotes import _deal, _item, _quote, _seller, _send_manual

    owner = await signup(client, mailbox)
    await _seller(admin_engine, owner)
    deal = await _deal(client, owner.headers, "erase-q", company="Rao Traders", email="asha@rao.in")
    await _item(client, owner.headers, deal, hsn="998314")
    quote = await _quote(client, owner.headers, deal, sameState=True)
    token = await _send_manual(client, owner.headers, quote["id"])
    link = f"/v1/public/quotes/{token}"
    seen = await client.get(link, headers={"User-Agent": "AshaPhone"})
    assert seen.status_code == 200 and "asha@rao.in" in seen.text
    accepted = await client.post(
        f"{link}/accept",
        json={"name": "Asha Rao", "contact": "asha.personal@rao.in", "agree": True, "version": 1},
    )
    assert accepted.status_code == 200, accepted.text
    phone = seen.json()["document"]["billTo"]["phone"]
    before = await client.get(f"/v1/quotes/{quote['id']}/events", headers=owner.headers)
    assert phone and phone in before.text
    [(contact,)] = [
        await _sql(
            admin_engine,
            "SELECT contact_id FROM deals d JOIN leads l ON l.id = d.lead_id WHERE d.id = :d",
            d=int(deal),
        )
    ]
    request = await _request(
        client,
        owner,
        "erasure",
        contact,
        requesterName="Ravi erase-q",
        requesterEmail="asha@rao.in",
        verified=True,
    )
    preview = await client.get(
        f"/v1/privacy/requests/{request['id']}/erasure-preview", headers=owner.headers
    )
    items = {i["key"]: i for i in preview.json()["items"]}
    assert items["quote_documents"]["count"] == 1 and items["quote_documents"]["action"] == (
        "anonymise"
    )
    done = await client.post(
        f"/v1/privacy/requests/{request['id']}/erase",
        headers=owner.headers,
        json={"confirm": "ERASE"},
    )
    assert done.status_code == 200, done.text

    # The link is withdrawn, its PDF with it.
    assert (await client.get(link)).status_code == 404
    assert (await client.get(f"{link}/pdf")).status_code == 404
    copy = await _sql(
        admin_engine,
        "SELECT document->'billTo', document->'shipTo', pdf_key FROM crm_quote_versions"
        " WHERE quote_id = :q",
        q=int(quote["id"]),
    )
    assert copy[0] == {} and copy[1] is None and copy[2] is None
    views = await _sql(
        admin_engine,
        "SELECT count(*) FILTER (WHERE ip IS NOT NULL OR user_agent IS NOT NULL), count(*)"
        " FROM crm_quote_events WHERE quote_id = :q",
        q=int(quote["id"]),
    )
    assert views[0] == 0 and views[1] >= 3
    # No event keeps where the quote went or who accepted it, whoever recorded it.
    kept = await _sql(
        admin_engine,
        "SELECT count(*) FROM crm_quote_events WHERE quote_id = :q"
        " AND (details ?| ARRAY['email', 'name', 'contact'] OR (kind = 'sent' AND details ? 'to'))",
        q=int(quote["id"]),
    )
    assert kept[0] == 0
    history = await client.get(f"/v1/quotes/{quote['id']}/events", headers=owner.headers)
    assert history.status_code == 200
    assert not any(v in history.text for v in (phone, "Asha Rao", "asha.personal@rao.in"))
    # The history is still append-only outside an erasure.
    with pytest.raises(Exception, match="append-only"):
        await _sql(
            admin_engine,
            "UPDATE crm_quote_events SET kind = 'viewed' WHERE quote_id = :q",
            q=int(quote["id"]),
        )
    staff = await client.get(f"/v1/quotes/{quote['id']}", headers=owner.headers)
    assert "asha@rao.in" not in staff.text and "Rao Traders" not in staff.text


async def test_erasure_takes_the_customer_out_of_their_quotes_text_documents_pdfs_and_history(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    import io
    from datetime import date

    import pypdf

    from tests.test_crm_quotes import _deal, _edit, _item, _quote, _seller, _send_manual

    owner = await signup(client, mailbox)
    h = owner.headers
    await _seller(admin_engine, owner)
    deal = await _deal(client, h, "erase-t", email="ravi.t@example.com")
    name, phone = "Ravi erase-t", "9000071234"
    await _item(client, h, deal, hsn="998314")
    # Declined on the link and cancelled by staff, each with a reason naming the person.
    declined = await _quote(client, h, deal, sameState=True)
    token = await _send_manual(client, h, declined["id"])
    said = await client.post(
        f"/v1/public/quotes/{token}/decline",
        json={"reason": f"{name} here, too costly; ring {phone}", "version": 1},
    )
    assert said.status_code == 200, said.text
    cancelled = await _quote(client, h, deal, sameState=True)
    held = await client.post(
        f"/v1/quotes/{cancelled['id']}/cancel", headers=h, json={"reason": f"{name} asked to wait"}
    )
    assert held.status_code == 200, held.text
    # Titled and noted with the person's name, sent and accepted with notes naming them.
    accepted = await _quote(client, h, deal, sameState=True)
    edited = await client.put(
        f"/v1/quotes/{accepted['id']}",
        headers=h,
        json=_edit(accepted, title=f"{name} - home", notes=f"For {name}, flat 4B"),
    )
    assert edited.status_code == 200, edited.text
    sent = await client.post(
        f"/v1/quotes/{accepted['id']}/send",
        headers=h,
        json={"channel": "manual", "note": f"Handed to {name} at site"},
    )
    assert sent.status_code == 200, sent.text
    yes = await client.patch(
        f"/v1/quotes/{accepted['id']}",
        headers=h,
        json={"status": "accepted", "note": f"{name} accepted by phone, {phone}"},
    )
    assert yes.status_code == 200, yes.text
    # A quote an invoice keeps, on the person's second deal, accepted with a note naming them.
    again = await client.post(
        "/v1/leads",
        headers={**h, "Idempotency-Key": "erase-t-2"},
        json={"name": name, "email": "ravi.t@example.com", "skipDuplicateCheck": True},
    )
    assert again.status_code == 201, again.text
    second = await client.post(
        f"/v1/leads/{again.json()['id']}/deal",
        headers=h,
        json={"name": "Order two", "amount": "0", "stage": "new"},
    )
    assert second.status_code == 200, second.text
    await _item(client, h, str(second.json()["id"]), hsn="998314")
    invoiced = await _quote(client, h, str(second.json()["id"]), sameState=True)
    ok = await client.patch(
        f"/v1/quotes/{invoiced['id']}",
        headers=h,
        json={"status": "accepted", "note": f"{name} said yes, {phone}"},
    )
    assert ok.status_code == 200, ok.text
    today = date.today().isoformat()
    billed = await client.post(
        f"/v1/finance/invoices/from-quote/{invoiced['id']}",
        headers=h,
        json={"invoice_date": today, "due_date": today},
    )
    assert billed.status_code == 201, billed.text
    # A skipped reminder's reason is Janus's own code; the reminders read it back.
    await _sql(
        admin_engine,
        "INSERT INTO crm_quote_events (tenant_id, quote_id, version, kind, actor_label, details)"
        " SELECT tenant_id, id, 1, 'reminder_skipped', 'Janus', '{\"reason\": \"no_channel\"}'"
        " FROM crm_quotes WHERE id = :q",
        q=int(declined["id"]),
    )
    everyone = [declined["id"], cancelled["id"], accepted["id"], invoiced["id"]]
    events = (
        "SELECT string_agg(kind || at::text || coalesce(actor_user_id::text, ''), ',' ORDER BY id)"
        " FROM crm_quote_events WHERE quote_id = :q"
    )
    history = [await _sql(admin_engine, events, q=int(q)) for q in everyone]
    quotes = [declined, cancelled, accepted]
    kept = (
        "SELECT q.number, q.status, q.total_paise, q.cgst_paise, q.sgst_paise,"
        " string_agg(i.description || i.hsn || i.taxable_paise, ',')"
        " FROM crm_quotes q JOIN crm_quote_items i ON i.quote_id = q.id WHERE q.id = :q"
        " GROUP BY q.id"
    )
    before = [await _sql(admin_engine, kept, q=int(q["id"])) for q in quotes]
    (contact,) = await _sql(
        admin_engine,
        "SELECT contact_id FROM deals d JOIN leads l ON l.id = d.lead_id WHERE d.id = :d",
        d=int(deal),
    )
    request = await _request(
        client, owner, "erasure", contact, requesterEmail="ravi.t@example.com", verified=True
    )
    done = await client.post(
        f"/v1/privacy/requests/{request['id']}/erase", headers=h, json={"confirm": "ERASE"}
    )
    assert done.status_code == 200, done.text

    for q, was in zip(quotes, before, strict=True):
        shown = await client.get(f"/v1/quotes/{q['id']}", headers=h)
        assert shown.json()["title"] == f"Deal {deal}"
        document = await client.get(f"/v1/quotes/{q['id']}/document", headers=h)
        assert document.json()["document"]["title"] == f"Deal {deal}"
        pdf = await client.get(f"/v1/quotes/{q['id']}/pdf", headers=h)
        assert pdf.status_code == 200
        printed = "".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf.content)).pages)
        stored = await _sql(
            admin_engine,
            "SELECT coalesce(string_agg(document::text || snapshot::text, ''), '')"
            " FROM crm_quote_versions WHERE quote_id = :q",
            q=int(q["id"]),
        )
        for text_ in (shown.text, document.text, printed, stored[0]):
            assert name not in text_ and phone not in text_
        # What the accounts need stays: number, status, amounts, tax and lines.
        assert await _sql(admin_engine, kept, q=int(q["id"])) == was
    # The history keeps every event, its time and who did it, but no note or reason anyone wrote,
    # on every quote of the person, the invoiced one too.
    for q, had in zip(everyone, history, strict=True):
        assert await _sql(admin_engine, events, q=int(q)) == had
        shown = await client.get(f"/v1/quotes/{q}/events", headers=h)
        assert shown.status_code == 200
        assert name not in shown.text and phone not in shown.text
    skipped = await _sql(
        admin_engine,
        "SELECT details->>'reason' FROM crm_quote_events WHERE kind = 'reminder_skipped'"
        " AND quote_id = :q",
        q=int(declined["id"]),
    )
    assert skipped[0] == "no_channel"
    # An invoiced quote keeps what the invoice rests on.
    (title,) = await _sql(
        admin_engine, "SELECT title FROM crm_quotes WHERE id = :q", q=int(invoiced["id"])
    )
    assert title == "Order two"


async def test_after_erasure_every_sent_version_of_a_quote_still_gives_its_pdf_without_them(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import io

    import pypdf

    from janus_api.core import blobstore
    from janus_api.crm.quotes_doc import render_pdf
    from tests.test_crm_quotes import _deal, _edit, _item, _quote, _seller, _send_manual

    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    owner = await signup(client, mailbox)
    h = owner.headers
    await _seller(admin_engine, owner)
    deal = await _deal(client, h, "erase-v", email="ravi.v@example.com")
    name = "Ravi erase-v"
    await _item(client, h, deal, hsn="998314")
    quote = await _quote(client, h, deal, sameState=True)
    url = f"/v1/quotes/{quote['id']}/pdf"
    for version in (1, 2):
        if version == 2:
            revised = await client.post(f"/v1/quotes/{quote['id']}/revise", headers=h, json={})
            assert revised.status_code == 201, revised.text
            quote = revised.json()
        edited = await client.put(
            f"/v1/quotes/{quote['id']}",
            headers=h,
            json=_edit(quote, title=f"{name} - v{version}", notes=f"For {name}"),
        )
        assert edited.status_code == 200, edited.text
        await _send_manual(client, h, quote["id"])
        before = await client.get(f"{url}?version={version}", headers=h)
        assert before.status_code == 200 and before.content.startswith(b"%PDF")
    (contact,) = await _sql(
        admin_engine,
        "SELECT contact_id FROM deals d JOIN leads l ON l.id = d.lead_id WHERE d.id = :d",
        d=int(deal),
    )
    request = await _request(
        client, owner, "erasure", contact, requesterEmail="ravi.v@example.com", verified=True
    )
    done = await client.post(
        f"/v1/privacy/requests/{request['id']}/erase", headers=h, json={"confirm": "ERASE"}
    )
    assert done.status_code == 200, done.text

    # Both sent versions: the PDF is the version's own stored (anonymised) document with its
    # document hash, not today's quote and not "never sent".
    for version in (1, 2):
        document, sha = await _sql(
            admin_engine,
            "SELECT document, sha256 FROM crm_quote_versions WHERE quote_id = :q AND version = :v",
            q=int(quote["id"]),
            v=version,
        )
        pdf = await client.get(f"{url}?version={version}", headers=h)
        assert pdf.status_code == 200, pdf.text
        assert pdf.content == render_pdf(document, sha)
        printed = "".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(pdf.content)).pages)
        assert f"Document {sha[:12]}" in printed and name not in printed
    never = await client.get(f"{url}?version=3", headers=h)
    assert never.status_code == 404


@pytest.mark.parametrize("invoiced", [True, False])
async def test_erasure_keeps_the_files_of_an_invoiced_signed_quote_its_chat_also_held(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    invoiced: bool,
) -> None:
    from datetime import date

    from janus_api.core import blobstore
    from janus_api.whatsapp.providers import email as email_provider
    from tests.test_crm_price_books_esign import _code, _png
    from tests.test_crm_quotes import FakeSmtp, _deal, _item, _quote, _seller

    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(email_provider, "_smtp", lambda account: FakeSmtp())
    owner = await signup(client, mailbox)
    h = owner.headers
    await _seller(admin_engine, owner)
    inbox = await client.post(
        "/v1/whatsapp/numbers/email",
        headers=h,
        json={
            "label": "Sales mail",
            "address": "sales@shop.example",
            "fromName": "Shop Sales",
            "smtpHost": "smtp.example.com",
            "smtpPort": 587,
            "smtpUsername": "sales@shop.example",
            "smtpPassword": "app-password",
        },
    )
    assert inbox.status_code == 201, inbox.text
    email = "ravi.signed@example.com"
    deal = await _deal(client, h, "erase-s", email=email)
    await _item(client, h, deal, hsn="9403")
    quote = await _quote(client, h, deal, sameState=True)
    sent = await client.post(
        f"/v1/quotes/{quote['id']}/send",
        headers=h,
        json={"channel": "email", "numberId": inbox.json()["id"]},
    )
    assert sent.status_code == 200, sent.text
    link = f"/v1/public/quotes/{str(sent.json()['link']).rsplit('/', 1)[1]}"
    who = {"name": "Ravi erase-s", "email": email, "version": 1}
    await client.post(f"{link}/sign/start", json=who)
    signed = await client.post(
        f"{link}/sign",
        json={**who, "signature": _png(), "agree": True, "code": _code(mailbox, email)},
    )
    assert signed.status_code == 200, signed.text
    # The chat's copy of the PDF is the version's file and the signed record's original.
    pdf_key, original, media = await _sql(
        admin_engine,
        "SELECT v.pdf_key, e.original_pdf_key, (SELECT string_agg(storage_key, ',')"
        " FROM chat_media) FROM crm_quote_versions v JOIN crm_quote_esign e"
        " ON e.quote_id = v.quote_id WHERE v.quote_id = :q",
        q=int(quote["id"]),
    )
    assert pdf_key == original == media
    if invoiced:
        today = date.today().isoformat()
        made = await client.post(
            f"/v1/finance/invoices/from-quote/{quote['id']}",
            headers=h,
            json={"invoice_date": today, "due_date": today},
        )
        assert made.status_code == 201, made.text
    (contact,) = await _sql(
        admin_engine,
        "SELECT contact_id FROM deals d JOIN leads l ON l.id = d.lead_id WHERE d.id = :d",
        d=int(deal),
    )
    request = await _request(client, owner, "erasure", contact, requesterEmail=email, verified=True)
    done = await client.post(
        f"/v1/privacy/requests/{request['id']}/erase", headers=h, json={"confirm": "ERASE"}
    )
    assert done.status_code == 200, done.text
    assert done.json()["erasure"]["filesNotRemovedYet"] == 0

    # The chat no longer points at any file, whichever way it went.
    chat = await _sql(
        admin_engine,
        "SELECT count(*) FILTER (WHERE storage_key IS NOT NULL OR filename <> '[erased]'),"
        " count(*) FROM chat_media",
    )
    assert chat[0] == 0 and chat[1] == 1
    left = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file())
    if not invoiced:
        assert left == []
        return
    # The invoice keeps the quote's version and its signed record, with every file they hold.
    held = await _sql(
        admin_engine,
        "SELECT v.pdf_key, e.original_pdf_key, e.signed_pdf_key, s.signature_key"
        " FROM crm_quote_versions v JOIN crm_quote_esign e ON e.quote_id = v.quote_id"
        " JOIN crm_quote_signatures s ON s.quote_id = v.quote_id AND s.party = 'customer'"
        " WHERE v.quote_id = :q",
        q=int(quote["id"]),
    )
    assert all(key and (tmp_path / key).is_file() for key in held)
    panel = (await client.get(f"/v1/quotes/{quote['id']}/signature", headers=h)).json()["signed"]
    assert panel["originalCheck"]["ok"] and panel["signedCheck"]["ok"], panel


async def test_erasure_of_a_customer_with_thousands_of_files_checks_them_in_one_query(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import AsyncSession

    from janus_api.privacy.service import _files_still_held

    monkeypatch.setattr(attachments, "UPLOAD_DIR", str(tmp_path))
    owner = await signup(client, mailbox)
    asha = await _lead(client, owner, "Asha Rao", "9800004501", "asha@example.in")
    ravi = await _lead(client, owner, "Ravi Iyer", "9800004502", "ravi@example.in")
    contact, other = [await _contact_id(admin_engine, lead["id"]) for lead in (asha, ravi)]
    # Years of files on the person; another customer's record holds one of them too.
    files = 10_500
    columns = "tenant_id, entity_type, entity_id, filename, content_type, size_bytes, storage_key"
    await _sql(
        admin_engine,
        f"INSERT INTO crm_attachments ({columns}, uploaded_by) SELECT :t, 'contact', :c,"
        " 'f.txt', 'text/plain', 1, 'bulk/' || n || '.txt', :u FROM generate_series(1, :n) n",
        t=owner.tenant_id,
        c=contact,
        u=owner.user_id,
        n=files,
    )
    await _sql(
        admin_engine,
        f"INSERT INTO crm_attachments ({columns}, uploaded_by)"
        " VALUES (:t, 'contact', :c, 'f.txt', 'text/plain', 1, 'bulk/7.txt', :u)",
        t=owner.tenant_id,
        c=other,
        u=owner.user_id,
    )
    (tmp_path / "bulk").mkdir()
    for n in (6, 7):
        (tmp_path / "bulk" / f"{n}.txt").write_text("x")

    # The check is one query however many keys it is given.
    statements: list[str] = []
    event.listen(
        admin_engine.sync_engine, "before_cursor_execute", lambda *a: statements.append(a[2])
    )
    keys = [f"bulk/{n}.txt" for n in range(1, files + 1)]
    async with AsyncSession(admin_engine) as db:
        assert await _files_still_held(db, owner.tenant_id, keys[:10]) == set(keys[:10])
        assert await _files_still_held(db, owner.tenant_id, keys) == set(keys)
    assert len(statements) == 2

    request = await _request(client, owner, "erasure", contact, verified=True)
    done = await client.post(
        f"/v1/privacy/requests/{request['id']}/erase",
        headers=owner.headers,
        json={"confirm": "ERASE"},
    )
    assert done.status_code == 200, done.text
    assert done.json()["erasure"]["filesNotRemovedYet"] == 0
    left = await _sql(
        admin_engine,
        "SELECT count(*) FROM crm_attachments WHERE tenant_id = :t AND entity_id = :c",
        t=owner.tenant_id,
        c=contact,
    )
    assert left[0] == 0
    assert not (tmp_path / "bulk" / "6.txt").exists() and (tmp_path / "bulk" / "7.txt").exists()
