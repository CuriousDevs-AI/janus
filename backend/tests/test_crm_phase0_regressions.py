"""Regressions from the CRM & Sales readiness audit (docs/plans/crm-sales-readiness.md)."""

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import signup


@pytest.fixture(autouse=True)
async def _remove_tags(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """The shared clean-up deletes companies but not CRM tags, which point at them."""
    yield
    async with admin_engine.begin() as db:
        await db.execute(text("DELETE FROM crm_lead_tags"))
        await db.execute(text("DELETE FROM crm_tags"))


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], key: str) -> dict:
    body = {
        "name": "Asha Traders",
        "company": "Asha Traders Pvt Ltd",
        "phone": "9876543210",
        "email": "asha@example.com",
        "requirement": "Bulk order of 40 cartons",
        "source": "manual",
    }
    created = await client.post("/v1/leads", headers={**headers, "Idempotency-Key": key}, json=body)
    assert created.status_code == 201, created.text
    return created.json()


async def test_changing_only_the_stage_keeps_everything_else(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "p0-stage")
    url = f"/v1/leads/{lead['id']}"

    status = await client.patch(
        url, headers=owner.headers, json={"requirementStatus": "evaluating"}
    )
    assert status.status_code == 200, status.text

    # What the lead page dropdown and the board send: the stage alone.
    moved = await client.patch(url, headers=owner.headers, json={"stage": "qualified"})
    assert moved.status_code == 200, moved.text
    after = moved.json()
    assert after["stage"] == "qualified"
    assert after["requirementStatus"] == "evaluating"
    assert after["contactName"] == "Asha Traders"
    assert after["email"] == "asha@example.com"
    assert after["requirement"] == "Bulk order of 40 cartons"


async def test_a_new_follow_up_replaces_the_open_one(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "p0-follow")
    notes = f"/v1/leads/{lead['id']}/notes"
    for day in ("2026-12-02", "2026-12-03"):
        body = {"body": "Called", "nextFollowUpOn": day}
        sent = await client.post(notes, headers=owner.headers, json=body)
        assert sent.status_code == 201, sent.text

    async with admin_engine.connect() as db:
        open_due = (
            (
                await db.execute(
                    text(
                        "SELECT (due_at AT TIME ZONE 'Asia/Kolkata')::date FROM crm_activities"
                        " WHERE lead_id = :id AND source = 'follow_up' AND completed_at IS NULL"
                    ),
                    {"id": int(lead["id"])},
                )
            )
            .scalars()
            .all()
        )
        follow_up_on = await db.scalar(
            text("SELECT next_follow_up_on FROM leads WHERE id = :id"), {"id": int(lead["id"])}
        )
    assert [str(d) for d in open_due] == ["2026-12-03"]
    assert str(follow_up_on) == "2026-12-03"


async def test_a_follow_up_withdraws_the_automatic_contact_tasks(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    """The automation's and the AI's call or email is withdrawn, not counted as a call made: the
    note completes only the follow-up it replaces, so it is one call in the figures. A meeting
    the rep planned by hand stays open, and the lead's date is the one the rep chose."""
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "p0-auto-follow")
    lead_id = int(lead["id"])
    async with admin_engine.begin() as db:
        for kind, source, due in (
            ("call", "automation", "2026-12-01 18:00+05:30"),
            ("email", "ai", "2026-12-02 09:00+05:30"),
            ("meeting", "manual", "2026-12-10 11:00+05:30"),
            ("call", "follow_up", "2026-12-02 10:00+05:30"),
        ):
            await db.execute(
                text(
                    "INSERT INTO crm_activities (tenant_id, kind, subject, lead_id, source,"
                    " due_at) SELECT tenant_id, :kind, :kind, id, :source,"
                    " CAST(CAST(:due AS text) AS timestamptz) FROM leads WHERE id = :id"
                ),
                {"kind": kind, "source": source, "due": due, "id": lead_id},
            )
    sent = await client.post(
        f"/v1/leads/{lead_id}/notes",
        headers=owner.headers,
        json={
            "body": "Asked for the rate card, call back Thursday",
            "nextFollowUpOn": "2026-12-03",
        },
    )
    assert sent.status_code == 201, sent.text

    async with admin_engine.connect() as db:
        rows = (
            await db.execute(
                text(
                    "SELECT source, completed_at IS NOT NULL, deleted_at IS NOT NULL, outcome,"
                    " outcome_note FROM crm_activities"
                    " WHERE lead_id = :id AND kind <> 'note' ORDER BY id"
                ),
                {"id": lead_id},
            )
        ).all()
    note = "Asked for the rate card, call back Thursday"
    # The withdrawn ones carry a fixed reason; the note's words stay on the note (T-crm-sales-159).
    withdrew = "Followed up by note."
    assert [tuple(r) for r in rows] == [
        ("automation", False, True, "cancelled", withdrew),
        ("ai", False, True, "cancelled", withdrew),
        ("manual", False, False, None, ""),
        ("follow_up", True, False, "completed", note),
        ("follow_up", False, False, None, ""),
    ]
    got = await client.get(f"/v1/leads/{lead_id}", headers=owner.headers)
    assert got.json()["nextFollowUpOn"] == "2026-12-03"


async def test_customer_and_lead_detail_load_with_their_activities(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "p0-detail")
    await client.post(
        f"/v1/leads/{lead['id']}/notes",
        headers=owner.headers,
        json={"body": "Called", "nextFollowUpOn": "2026-12-02"},
    )
    lead_detail = await client.get(f"/v1/leads/{lead['id']}/detail", headers=owner.headers)
    assert lead_detail.status_code == 200, lead_detail.text
    contact = await client.get(f"/v1/contacts/{lead['customerId']}/detail", headers=owner.headers)
    assert contact.status_code == 200, contact.text


async def test_a_leads_tags_can_be_read(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "p0-tags")
    tag = await client.post("/v1/tags", headers=owner.headers, json={"name": "VIP"})
    assert tag.status_code == 201, tag.text
    attached = await client.post(
        f"/v1/leads/{lead['id']}/tags", headers=owner.headers, json={"tagId": tag.json()["id"]}
    )
    assert attached.status_code == 204, attached.text
    listed = await client.get(f"/v1/leads/{lead['id']}/tags", headers=owner.headers)
    assert listed.status_code == 200, listed.text
    assert [t["name"] for t in listed.json()] == ["VIP"]
    missing = await client.get("/v1/leads/999999/tags", headers=owner.headers)
    assert missing.status_code == 404
