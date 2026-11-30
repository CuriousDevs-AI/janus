"""Phase 2, leads: the shared pool and claiming, round-robin from sources, converting only through a
deal, and bulk changes in one request (docs/plans/crm-sales-readiness.md)."""

from datetime import date

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.core.db import session_factory
from janus_api.core.tenancy import set_context
from janus_api.crm.service import capture, manual_connection
from janus_api.sources.models import IngestReceipt
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup


async def _team(client: httpx.AsyncClient, mailbox: Mailbox) -> tuple[Account, dict[str, str]]:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    return owner, rep


async def _from_source(tenant_id: int, phone: str, owner_id: int | None = None) -> int:
    """A lead arriving from a source, the way the ingestion worker records it: a receipt on a
    connection, then capture with no person behind it."""
    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        connection = await manual_connection(db, tenant_id)
        receipt = IngestReceipt(
            tenant_id=tenant_id,
            connection_id=connection.id,
            idempotency_key=f"test-{phone}",
            payload_hash=phone,
            received_day=date.today(),
        )
        db.add(receipt)
        await db.flush()
        _contact, lead_id, _ = await capture(
            db,
            tenant_id,
            receipt.id,
            {"name": f"Caller {phone}", "phone": phone},
            owner_id,
            "webhook",
        )
    return lead_id


async def test_unassigned_leads_are_a_pool_anyone_can_claim_once(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep = await _team(client, mailbox)
    lead_id = await _from_source(owner.tenant_id, "9000000601")

    pool = [lead["id"] for lead in (await client.get("/v1/leads", headers=rep)).json()]
    assert str(lead_id) in pool

    taken = await client.post(f"/v1/leads/{lead_id}/claim", headers=rep)
    assert taken.status_code == 200, taken.text
    again = await client.post(f"/v1/leads/{lead_id}/claim", headers=owner.headers)
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "already_claimed"

    # A rep cannot delete leads at all (a manager's decision; a rep marks a lead lost).
    other = await _from_source(owner.tenant_id, "9000000602")
    deleted = await client.post(
        "/v1/leads/bulk-delete", headers=rep, json={"leadIds": [str(other)]}
    )
    assert deleted.status_code == 403


async def test_round_robin_gives_each_new_source_lead_to_the_next_person(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep = await _team(client, mailbox)
    async with admin_engine.connect() as db:
        rep_id = await db.scalar(text("SELECT id FROM users WHERE email = 'rep@example.com'"))
    crm_id = (await client.get("/v1/crm-workspaces", headers=owner.headers)).json()[0]["id"]

    empty = await client.patch(
        f"/v1/crm-workspaces/{crm_id}",
        headers=owner.headers,
        json={"assignmentMode": "round_robin"},
    )
    assert empty.status_code == 422

    turned_on = await client.patch(
        f"/v1/crm-workspaces/{crm_id}",
        headers=owner.headers,
        json={
            "assignmentMode": "round_robin",
            "assignmentMembers": [str(owner.user_id), str(rep_id)],
        },
    )
    assert turned_on.status_code == 200, turned_on.text

    leads = [await _from_source(owner.tenant_id, f"90000007{i:02d}") for i in range(4)]
    async with admin_engine.connect() as db:
        owners = (
            (
                await db.execute(
                    text("SELECT owner_id FROM leads WHERE id = ANY(:ids) ORDER BY id"),
                    {"ids": leads},
                )
            )
            .scalars()
            .all()
        )
    assert owners == [owner.user_id, rep_id, owner.user_id, rep_id]


async def test_a_lead_is_converted_only_by_creating_its_deal(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    made = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "conv-1"},
        json={"name": "Asha", "phone": "9000000801"},
    )
    lead_id = made.json()["id"]
    plain = await client.patch(
        f"/v1/leads/{lead_id}", headers=owner.headers, json={"stage": "converted"}
    )
    assert plain.status_code == 422
    assert plain.json()["error"]["code"] == "convert_with_deal"
    bulk = await client.post(
        "/v1/leads/bulk-stage",
        headers=owner.headers,
        json={"leadIds": [lead_id], "stage": "converted"},
    )
    assert bulk.status_code == 422


async def test_bulk_lost_needs_a_reason_and_clears_follow_ups(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    ids = []
    for i in range(2):
        made = await client.post(
            "/v1/leads",
            headers={**owner.headers, "Idempotency-Key": f"lost-{i}"},
            json={"name": f"Lead {i}", "phone": f"90000009{i:02d}"},
        )
        ids.append(made.json()["id"])
        await client.post(
            f"/v1/leads/{ids[-1]}/notes",
            headers=owner.headers,
            json={"body": "Called", "nextFollowUpOn": "2026-12-05"},
        )
    no_reason = await client.post(
        "/v1/leads/bulk-stage", headers=owner.headers, json={"leadIds": ids, "stage": "lost"}
    )
    assert no_reason.status_code == 422
    done = await client.post(
        "/v1/leads/bulk-stage",
        headers=owner.headers,
        json={"leadIds": ids, "stage": "lost", "lostCategory": "price"},
    )
    assert done.status_code == 200 and done.json()["affected"] == 2
    async with admin_engine.connect() as db:
        left = await db.scalar(
            text(
                "SELECT count(*) FROM leads WHERE id = ANY(:ids) AND next_follow_up_on IS NOT NULL"
            ),
            {"ids": [int(i) for i in ids]},
        )
    assert left == 0


async def test_a_workspace_with_members_is_only_for_them(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep = await _team(client, mailbox)
    made = await client.post("/v1/crm-workspaces", headers=owner.headers, json={"name": "Exports"})
    assert made.status_code == 201, made.text
    exports = made.json()["id"]

    # No members yet: open to everyone with CRM access.
    assert (await client.get(f"/v1/leads?crm_id={exports}", headers=rep)).status_code == 200

    async with admin_engine.connect() as db:
        owner_membership = await db.scalar(
            text("SELECT id FROM memberships WHERE user_id = :u"), {"u": owner.user_id}
        )
    added = await client.post(
        f"/v1/crm-workspaces/{exports}/members",
        headers=owner.headers,
        json={"membershipId": str(owner_membership), "role": "manager"},
    )
    assert added.status_code in (200, 201), added.text

    # Now it has members, and the rep is not one of them.
    assert (await client.get(f"/v1/leads?crm_id={exports}", headers=rep)).status_code == 404
