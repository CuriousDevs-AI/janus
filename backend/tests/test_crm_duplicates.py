"""Duplicate customers are found the way they really happen, and merging keeps everything.

The worker finds them (crm/background.py); opening the page only reads what it found."""

import asyncio
import json
import os
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.crm.background import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _drain(worker: async_sessionmaker[AsyncSession]) -> None:
    for _ in range(50):
        if not await run_once(worker):
            return
    raise AssertionError("The worker never ran out of CRM jobs")


async def _scan(
    client: httpx.AsyncClient, owner: Account, worker: async_sessionmaker[AsyncSession]
) -> list[dict]:
    asked = await client.post("/v1/duplicates/scan", headers=owner.headers)
    assert asked.status_code == 202, asked.text
    assert asked.json()["scanning"] is True
    await _drain(worker)
    status = (await client.get("/v1/duplicates/scan", headers=owner.headers)).json()
    assert status["scanning"] is False and status["scannedAt"]
    return list((await client.get("/v1/duplicates/contact", headers=owner.headers)).json())


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], key: str, **body: str) -> dict:
    made = await client.post("/v1/leads", headers={**headers, "Idempotency-Key": key}, json=body)
    assert made.status_code in (200, 201), made.text
    return dict(made.json())


async def test_same_person_twice_is_found_and_merged_into_one(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    # One buyer, entered twice: once from a call (phone), once from the website (email).
    first = await _lead(
        client, owner.headers, "d1", name="Ravi Shah", phone="9000001001", company="Shah Traders"
    )
    second = await _lead(
        client, owner.headers, "d2", name="ravi  shah", email="ravi@shah.in", company="SHAH TRADERS"
    )
    await _lead(client, owner.headers, "d3", name="Someone Else", phone="9000001002")
    async with admin_engine.begin() as db:
        for lead in (first, second):
            lead["contactId"] = str(
                await db.scalar(
                    text("SELECT contact_id FROM leads WHERE id = :id"), {"id": int(lead["id"])}
                )
            )

    # Opening the page finds nothing new and writes nothing: the worker looks.
    assert (await client.get("/v1/duplicates/contact", headers=owner.headers)).json() == []
    async with admin_engine.begin() as db:
        mine = text("SELECT count(*) FROM crm_duplicate_groups WHERE tenant_id = :t")
        assert await db.scalar(mine, {"t": owner.tenant_id}) == 0
    groups = await _scan(client, owner, worker)
    assert len(groups) == 1 and groups[0]["matchField"] == "name_company"
    ids = {e["id"] for e in groups[0]["entities"]}
    assert ids == {first["contactId"], second["contactId"]}

    merged = await client.post(
        f"/v1/duplicates/{groups[0]['id']}/merge",
        headers=owner.headers,
        json={"winnerId": first["contactId"]},
    )
    assert merged.status_code == 200, merged.text
    async with admin_engine.begin() as db:
        kept = (
            await db.execute(
                text("SELECT phone_e164, email FROM contacts WHERE id = :id"),
                {"id": int(first["contactId"])},
            )
        ).one()
        leads = await db.scalar(
            text("SELECT count(*) FROM leads WHERE contact_id = :id"),
            {"id": int(first["contactId"])},
        )
        gone = await db.scalar(
            text("SELECT archived_at IS NOT NULL FROM contacts WHERE id = :id"),
            {"id": int(second["contactId"])},
        )
    # The kept customer now has both the phone and the email, and both leads.
    assert kept == ("+919000001001", "ravi@shah.in") and leads == 2 and gone
    assert (await client.get("/v1/duplicates/contact", headers=owner.headers)).json() == []
    # Scanning again after the merge raises nothing.
    assert await _scan(client, owner, worker) == []


async def _contact(db: AsyncSession, tenant_id: int, **fields: str) -> int:
    fields = {"company": "", **fields}
    columns = ", ".join(["tenant_id", *fields])
    values = ", ".join([":tenant_id", *(f":{k}" for k in fields)])
    return int(
        await db.scalar(
            text(f"INSERT INTO contacts ({columns}) VALUES ({values}) RETURNING id"),
            {"tenant_id": tenant_id, **fields},
        )
    )


async def test_phone_written_another_way_and_similar_names_are_found(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    t = owner.tenant_id
    async with admin_engine.begin() as db:
        # One number, imported once with +91 and once with a leading 0.
        p1 = await _contact(db, t, name="Meena Iyer", phone_e164="+919812345678")
        p2 = await _contact(db, t, name="M. Iyer", phone_e164="09812345678")
        # A spelling slip at the same company.
        s1 = await _contact(db, t, name="Rajesh Kumar", company="Kumar Steel", email="r@ks.in")
        s2 = await _contact(db, t, name="Rajesh Kumaar", company="kumar steel", email="rk@ks.in")
        # The same work email domain, no company typed.
        d1 = await _contact(db, t, name="Sanjay Gupta", email="sanjay@guptafoods.in")
        d2 = await _contact(db, t, name="Sanjay Gupt", email="accounts@guptafoods.in")
        # Two people, not one: different names at one company, similar names on Gmail.
        await _contact(
            db, t, name="Rakesh Sharma", company="Sharma Paints", phone_e164="+919800000001"
        )
        await _contact(
            db, t, name="Mukesh Sharma", company="Sharma Paints", phone_e164="+919800000002"
        )
        await _contact(db, t, name="Amit Verma", email="amit.v@gmail.com")
        await _contact(db, t, name="Amit Varma", email="amitvarma@gmail.com")
        # Different last ten digits.
        await _contact(db, t, name="Other", phone_e164="+919812345679")

    groups = await _scan(client, owner, worker)
    found = {(g["matchField"], frozenset(int(i) for i in g["entityIds"])) for g in groups}
    assert found == {
        ("phone", frozenset({p1, p2})),
        ("similar_name", frozenset({s1, s2})),
        ("similar_name", frozenset({d1, d2})),
    }

    # Dismissed stays dismissed; a group that stops matching goes away on the next check.
    dismissed = next(g for g in groups if g["matchField"] == "phone")
    gone = await client.post(f"/v1/duplicates/{dismissed['id']}/dismiss", headers=owner.headers)
    assert gone.status_code == 204
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE contacts SET name = 'Ritu Das' WHERE id = :id"), {"id": s2})
    left = await _scan(client, owner, worker)
    assert [frozenset(int(i) for i in g["entityIds"]) for g in left] == [frozenset({d1, d2})]


async def test_the_list_is_paged_and_counts_every_waiting_group(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    t = owner.tenant_id
    groups: list[int | None] = []
    people: list[list[int]] = []
    async with admin_engine.begin() as db:
        for n in range(5):
            pair = [await _contact(db, t, name=f"Person {n}") for _ in range(2)]
            people.append(pair)
            groups.append(
                await db.scalar(
                    text(
                        "INSERT INTO crm_duplicate_groups (tenant_id, entity_type, match_field,"
                        " match_value, entity_ids) VALUES (:t, 'contact', 'name_company', :v,"
                        " CAST(:ids AS json)) RETURNING id"
                    ),
                    {"t": t, "v": f"person {n}", "ids": json.dumps(pair)},
                )
            )
        # The second group has one customer left: no longer a duplicate, on no page or total.
        await db.execute(
            text("UPDATE contacts SET archived_at = now() WHERE id = :id"), {"id": people[1][0]}
        )
    expected = [str(g) for n, g in enumerate(groups) if n != 1]

    async def page(after: str) -> tuple[list[str], str, str]:
        got = await client.get(
            f"/v1/duplicates/contact?limit=2&after_id={after}", headers=owner.headers
        )
        assert got.status_code == 200, got.text
        assert all(len(g["entities"]) == 2 for g in got.json())
        headers = got.headers
        return [g["id"] for g in got.json()], headers["X-Total-Count"], headers["X-Before-Count"]

    assert await page("0") == (expected[:2], "4", "0")
    assert await page(expected[1]) == (expected[2:], "4", "2")
    assert await page(expected[3]) == ([], "4", "4")

    # Merging one takes it off the list and the total.
    merged = await client.post(
        f"/v1/duplicates/{expected[0]}/merge",
        headers=owner.headers,
        json={"winnerId": str(people[0][0])},
    )
    assert merged.status_code == 200, merged.text
    assert await page("0") == (expected[1:3], "3", "0")
    # The second page, from where it began before: one group now comes before it, not two, so it
    # reads "2–3 of 3" and nothing is left after it.
    assert await page(expected[1]) == (expected[2:], "3", "1")


async def test_new_customers_are_checked_without_anyone_asking(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    await _lead(
        client, owner.headers, "n1", name="Kavita Rao", phone="9000002001", company="Rao & Co"
    )
    await _lead(
        client, owner.headers, "n2", name="Kavita Rao", email="k@raoco.in", company="Rao & Co"
    )
    async with worker() as db, db.begin():
        await db.execute(text("SELECT public.enqueue_crm_sweeps()"))
    await _drain(worker)
    groups = (await client.get("/v1/duplicates/contact", headers=owner.headers)).json()
    assert [g["matchField"] for g in groups] == ["name_company"]


async def test_only_company_wide_people_can_ask_for_a_check(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    assert (await client.post("/v1/duplicates/scan", headers=rep)).status_code == 403
    assert (await client.get("/v1/duplicates/scan", headers=rep)).status_code == 403


async def _merge_pair(
    client: httpx.AsyncClient,
    owner: Account,
    admin_engine: AsyncEngine,
    key: str,
    kept: dict[str, str],
    other: dict[str, str],
) -> tuple[str, str]:
    """Two leads for one person; returns their customers (the one to keep first)."""
    ids = []
    for n, body in enumerate((kept, other)):
        lead = await _lead(client, owner.headers, f"{key}{n}", company=f"{key} Co", **body)
        async with admin_engine.begin() as db:
            ids.append(
                str(
                    await db.scalar(
                        text("SELECT contact_id FROM leads WHERE id = :id"), {"id": int(lead["id"])}
                    )
                )
            )
    return ids[0], ids[1]


async def test_merging_keeps_the_stricter_consent_and_its_history(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    kept, other = await _merge_pair(
        client,
        owner,
        admin_engine,
        "consent",
        {"name": "Meera Kumar", "phone": "9000002001"},
        {"name": "Meera Kumar", "phone": "9000002002", "email": "meera@kumar.in"},
    )
    # The other record said do not contact; the kept one had opted in to email and WhatsApp.
    for contact, body in (
        (other, {"doNotContact": True, "emailOptIn": False, "whatsappOptIn": False}),
        (
            kept,
            {
                "emailOptIn": True,
                "whatsappOptIn": True,
                "doNotContact": False,
                "consentSource": "Signed order form",
            },
        ),
    ):
        saved = await client.patch(
            f"/v1/contacts/{contact}/consent", headers=owner.headers, json=body
        )
        assert saved.status_code == 200, saved.text
    [group] = await _scan(client, owner, worker)
    merged = await client.post(
        f"/v1/duplicates/{group['id']}/merge", headers=owner.headers, json={"winnerId": kept}
    )
    assert merged.status_code == 200, merged.text
    detail = (await client.get(f"/v1/contacts/{kept}/detail", headers=owner.headers)).json()[
        "contact"
    ]
    assert detail["email"] == "meera@kumar.in"
    assert detail["doNotContact"] is True and detail["emailOptIn"] is False
    async with admin_engine.begin() as db:
        moved = await db.scalar(
            text("SELECT count(*) FROM crm_consent_events WHERE contact_id = :o"),
            {"o": int(other)},
        )
        history = await db.scalar(
            text("SELECT count(*) FROM crm_consent_events WHERE contact_id = :k"),
            {"k": int(kept)},
        )
    assert moved == 0 and history >= 5

    # Two customers who may both be reached stay reachable.
    kept, other = await _merge_pair(
        client,
        owner,
        admin_engine,
        "open",
        {"name": "Arun Patel", "phone": "9000002003"},
        {"name": "Arun Patel", "email": "arun@patel.in"},
    )
    [group] = await _scan(client, owner, worker)
    merged = await client.post(
        f"/v1/duplicates/{group['id']}/merge", headers=owner.headers, json={"winnerId": kept}
    )
    assert merged.status_code == 200, merged.text
    detail = (await client.get(f"/v1/contacts/{kept}/detail", headers=owner.headers)).json()[
        "contact"
    ]
    assert detail["doNotContact"] is False and detail["email"] == "arun@patel.in"


async def test_after_a_merge_the_kept_customer_holds_everything_for_export_and_erasure(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    kept, other = await _merge_pair(
        client,
        owner,
        admin_engine,
        "files",
        {"name": "Sunil Verma", "phone": "9000002011"},
        {"name": "Sunil Verma", "phone": "9000002012", "email": "sunil@verma.in"},
    )
    uploaded = await client.post(
        f"/v1/attachments/contact/{other}",
        headers=owner.headers,
        files={"file": ("order.txt", b"40 chairs", "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    saved = await client.patch(
        f"/v1/contacts/{other}/consent",
        headers=owner.headers,
        json={"emailOptIn": True, "whatsappOptIn": False, "consentSource": "Website form"},
    )
    assert saved.status_code == 200, saved.text
    # A ticket opened for the other record, under a text only its link ties to the person.
    ticket = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={
            "external_key": "merge-1",
            "subject": "Chairs arrived broken",
            "customer": "S. Verma (shop)",
            "contact_id": other,
            "priority": "high",
        },
    )
    assert ticket.status_code == 201, ticket.text
    [group] = await _scan(client, owner, worker)
    merged = await client.post(
        f"/v1/duplicates/{group['id']}/merge", headers=owner.headers, json={"winnerId": kept}
    )
    assert merged.status_code == 200, merged.text
    files = (await client.get(f"/v1/attachments/contact/{kept}", headers=owner.headers)).json()
    assert [f["filename"] for f in files] == ["order.txt"]

    async def request(kind: str) -> str:
        made = await client.post(
            "/v1/privacy/requests",
            headers=owner.headers,
            json={
                "kind": kind,
                "requesterName": "Sunil Verma",
                "requesterEmail": "sunil@verma.in",
                "contactId": kept,
                "verified": True,
            },
        )
        assert made.status_code == 201, made.text
        return str(made.json()["id"])

    export = await client.get(
        f"/v1/privacy/requests/{await request('access')}/export", headers=owner.headers
    )
    assert export.status_code == 200, export.text
    data = export.json()["data"]
    assert [f["filename"] for f in data["files"]] == ["order.txt"]
    # The other record's consent (given on the website form) is in the kept one's history.
    assert any("Website form" in json.dumps(e) for e in data["consentHistory"])
    assert [t["customer"] for t in data["supportTickets"]] == ["S. Verma (shop)"]
    erased = await client.post(
        f"/v1/privacy/requests/{await request('erasure')}/erase",
        headers=owner.headers,
        json={"confirm": "ERASE"},
    )
    assert erased.status_code == 200, erased.text
    [moved] = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    assert moved["contact_id"] == kept and moved["customer"] is None
    assert (await client.get("/v1/support/tickets?q=verma", headers=owner.headers)).json() == []
    async with admin_engine.begin() as db:
        left = (
            await db.execute(
                text(
                    "SELECT name, company, consent_source, (SELECT count(*) FROM crm_attachments a"
                    " WHERE a.tenant_id = c.tenant_id AND a.entity_id = c.id"
                    " AND a.entity_type = 'contact'),"
                    " (SELECT count(*) FROM crm_consent_events e WHERE e.contact_id = c.id)"
                    " FROM contacts c WHERE id = :o"
                ),
                {"o": int(other)},
            )
        ).one()
        files_left = await db.scalar(
            text("SELECT count(*) FROM crm_attachments WHERE tenant_id = :t"),
            {"t": owner.tenant_id},
        )
    # Where its consent came from moved with the consent log; the archived record keeps none.
    assert left == (f"Merged into customer #{kept}", "", None, 0, 0) and files_left == 0
    archived = await client.get(f"/v1/contacts/{other}", headers=owner.headers)
    assert archived.status_code == 200 and archived.json()["consentSource"] is None


async def test_erasing_the_kept_customer_takes_out_what_the_merged_record_was_called(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    kept, other = await _merge_pair(
        client,
        owner,
        admin_engine,
        "surname",
        {"name": "Meenal Kumarqa", "phone": "9000001108", "email": "meenal@example.com"},
        {"name": "Meenal Kumaarqa", "phone": "9000001109", "email": "mkumaar@example.com"},
    )
    ticket = {"priority": "low", "customer": "Meenal Kumaarqa"}
    subject = "Delivery for Meenal Kumaarqa, 9000001109 or mkumaar@example.com"
    booked = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={**ticket, "external_key": "m-1", "subject": subject, "contact_id": other},
    )
    assert booked.status_code == 201, booked.text
    renewals = {"state": {"renewals": [{"id": "r", "customerId": other, "customerName": "Meenal"}]}}
    saved = await client.put(
        "/v1/workspace-state/janus.renewals.v1",
        headers=owner.headers,
        json={"data": renewals, "expected_version": 0},
    )
    assert saved.status_code == 200, saved.text
    await _merge_pair(
        client,
        owner,
        admin_engine,
        "others",
        {"name": "Rajesh Iyerqa", "phone": "9000001118"},
        {"name": "Rajesh Iyerrqa", "phone": "9000001119"},
    )
    groups = await _scan(client, owner, worker)
    assert len(groups) == 2
    [group] = [g for g in groups if kept in g["entityIds"]]
    [unrelated] = [g for g in groups if kept not in g["entityIds"]]
    assert "kumaarqa" in group["matchValue"]
    merged = await client.post(
        f"/v1/duplicates/{group['id']}/merge", headers=owner.headers, json={"winnerId": kept}
    )
    assert merged.status_code == 200, merged.text
    made = await client.post(
        "/v1/privacy/requests",
        headers=owner.headers,
        json={
            "kind": "erasure",
            "requesterName": "Meenal Kumarqa",
            "requesterEmail": "meenal@example.com",
            "contactId": kept,
            "verified": True,
        },
    )
    assert made.status_code == 201, made.text
    erased = await client.post(
        f"/v1/privacy/requests/{made.json()['id']}/erase",
        headers=owner.headers,
        json={"confirm": "ERASE"},
    )
    assert erased.status_code == 200, erased.text
    [row] = (await client.get("/v1/support/tickets", headers=owner.headers)).json()
    assert row["subject"] == "Delivery for [erased], [erased] or [erased]"
    for q in ("Kumaarqa", "9000001109", "mkumaar"):
        found = await client.get(f"/v1/support/tickets?q={q}", headers=owner.headers)
        assert found.json() == [], q
    stored = await client.get("/v1/workspace-state/janus.renewals.v1", headers=owner.headers)
    assert stored.json()["data"]["state"]["renewals"][0]["customerName"] == "[erased]"
    async with admin_engine.begin() as db:
        left = await db.execute(
            text("SELECT merged_from, erased_at IS NOT NULL FROM contacts WHERE id IN (:k, :o)"),
            {"k": int(kept), "o": int(other)},
        )
        assert [tuple(r) for r in left] == [(None, True), (None, True)]
        matched = await db.execute(
            text("SELECT id, match_value FROM crm_duplicate_groups WHERE tenant_id = :t"),
            {"t": owner.tenant_id},
        )
        assert {str(i): value for i, value in matched} == {
            group["id"]: "[erased]",
            unrelated["id"]: unrelated["matchValue"],
        }


async def test_a_merge_keeps_an_opt_out_from_the_other_records_consent_log(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    kept, other = await _merge_pair(
        client,
        owner,
        admin_engine,
        "calls",
        {"name": "Meera Kumar", "phone": "9000002101"},
        {"name": "Meera Kumar", "phone": "9000002102", "email": "meera@kumar.in"},
    )
    # The other record withdrew calls and SMS; the kept one granted them later.
    for contact, action in ((other, "withdrawn"), (kept, "granted")):
        for purpose in ("calls", "sms"):
            said = await client.post(
                f"/v1/privacy/people/{contact}/consent",
                headers=owner.headers,
                json={"purpose": purpose, "action": action, "note": "Told us"},
            )
            assert said.status_code == 201, said.text
    [group] = await _scan(client, owner, worker)
    merged = await client.post(
        f"/v1/duplicates/{group['id']}/merge", headers=owner.headers, json={"winnerId": kept}
    )
    assert merged.status_code == 200, merged.text
    now = (await client.get(f"/v1/privacy/people/{kept}/consent", headers=owner.headers)).json()
    for purpose in ("calls", "sms"):
        assert now["state"][purpose]["action"] == "withdrawn"
        assert now["state"][purpose]["note"] == (
            f"Merged with customer #{other}; an opt-out on either record stands"
        )
    call = await client.post(f"/v1/contacts/{kept}/calls/browser", headers=owner.headers)
    assert call.status_code == 422, call.text


CHANNELS = ("calls", "sms", "marketing_email", "whatsapp")


async def _say(
    client: httpx.AsyncClient, owner: Account, contact: str, purpose: str, action: str
) -> None:
    said = await client.post(
        f"/v1/privacy/people/{contact}/consent",
        headers=owner.headers,
        json={"purpose": purpose, "action": action, "note": "Told us"},
    )
    assert said.status_code == 201, said.text


@pytest.mark.parametrize("keep_the_withdrawn", [True, False])
async def test_a_merge_keeps_a_withdrawal_whichever_record_is_kept(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
    keep_the_withdrawn: bool,
) -> None:
    owner = await signup(client, mailbox)
    withdrew, granted = await _merge_pair(
        client,
        owner,
        admin_engine,
        "either",
        {"name": "Meera Kumar", "phone": "9000002301", "email": "meera@kumar.in"},
        {"name": "Meera Kumar", "phone": "9000002302"},
    )
    # One record withdrew every channel; the other granted them all afterwards.
    for purpose in CHANNELS:
        await _say(client, owner, withdrew, purpose, "withdrawn")
    for purpose in CHANNELS:
        await _say(client, owner, granted, purpose, "granted")
    kept, other = (withdrew, granted) if keep_the_withdrawn else (granted, withdrew)
    [group] = await _scan(client, owner, worker)
    merged = await client.post(
        f"/v1/duplicates/{group['id']}/merge", headers=owner.headers, json={"winnerId": kept}
    )
    assert merged.status_code == 200, merged.text
    now = (await client.get(f"/v1/privacy/people/{kept}/consent", headers=owner.headers)).json()
    for purpose in CHANNELS:
        last = now["state"][purpose]
        assert last["action"] == "withdrawn", (purpose, last)
        assert last["note"] == f"Merged with customer #{other}; an opt-out on either record stands"
    assert "call_recording" not in now["state"]
    async with admin_engine.begin() as db:
        flags = (
            await db.execute(
                text("SELECT email_opt_in, whatsapp_opt_in FROM contacts WHERE id = :k"),
                {"k": int(kept)},
            )
        ).one()
    assert tuple(flags) == (False, False)
    call = await client.post(f"/v1/contacts/{kept}/calls/browser", headers=owner.headers)
    assert call.status_code == 422 and call.json()["error"]["code"] == "consent_withdrawn"


async def test_a_merge_of_three_keeps_grants_both_gave_and_every_withdrawal(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    ids = []
    for n, phone in enumerate(("9000002401", "9000002402", "9000002403")):
        lead = await _lead(
            client, owner.headers, f"three{n}", name="Ravi Menon", phone=phone, company="Menon Co"
        )
        async with admin_engine.begin() as db:
            ids.append(
                str(
                    await db.scalar(
                        text("SELECT contact_id FROM leads WHERE id = :id"), {"id": int(lead["id"])}
                    )
                )
            )
    kept, first, second = ids
    # Calls: granted by all. SMS: the kept one withdrew, the others granted later.
    # WhatsApp: the first other withdrew, the second granted later. Email: never asked.
    for contact in ids:
        await _say(client, owner, contact, "calls", "granted")
    await _say(client, owner, kept, "sms", "withdrawn")
    await _say(client, owner, first, "whatsapp", "withdrawn")
    for contact, purpose in ((first, "sms"), (second, "sms"), (second, "whatsapp")):
        await _say(client, owner, contact, purpose, "granted")
    [group] = await _scan(client, owner, worker)
    assert sorted(group["entityIds"]) == sorted(ids), group
    merged = await client.post(
        f"/v1/duplicates/{group['id']}/merge", headers=owner.headers, json={"winnerId": kept}
    )
    assert merged.status_code == 200, merged.text
    now = (await client.get(f"/v1/privacy/people/{kept}/consent", headers=owner.headers)).json()
    assert {p: last["action"] for p, last in now["state"].items()} == {
        "calls": "granted",
        "sms": "withdrawn",
        "whatsapp": "withdrawn",
    }


async def test_a_merge_keeps_no_archived_customer_and_runs_once(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],
) -> None:
    owner = await signup(client, mailbox)
    kept, other = await _merge_pair(
        client,
        owner,
        admin_engine,
        "shah",
        {"name": "Nikhil Shah", "phone": "9000002201"},
        {"name": "Nikhil Shah", "phone": "9000002202", "email": "nikhil@shah.in"},
    )
    [group] = await _scan(client, owner, worker)
    archived = await client.post(f"/v1/contacts/{kept}/archive", headers=owner.headers)
    assert archived.status_code == 204, archived.text
    refused = await client.post(
        f"/v1/duplicates/{group['id']}/merge", headers=owner.headers, json={"winnerId": kept}
    )
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "winner_archived"
    assert "Restore the customer first" in refused.json()["error"]["message"]
    async with admin_engine.begin() as db:
        left = await db.scalar(
            text("SELECT archived_at IS NULL FROM contacts WHERE id = :o"), {"o": int(other)}
        )
    assert left is True

    # Two people merging the same group at once: one merges, the other is told it is done.
    restored = await client.post(f"/v1/contacts/{kept}/restore", headers=owner.headers)
    assert restored.status_code == 204, restored.text
    both = await asyncio.gather(
        *(
            client.post(
                f"/v1/duplicates/{group['id']}/merge",
                headers=owner.headers,
                json={"winnerId": winner},
            )
            for winner in (kept, other)
        )
    )
    assert sorted(r.status_code for r in both) == [200, 409], [r.text for r in both]
    assert next(r for r in both if r.status_code == 409).json()["error"]["code"] == (
        "group_resolved"
    )
