# ruff: noqa: F811  (the shared `number` fixture is imported, then used by name)
"""Starting a chat from a mobile number: the customer and lead are found or made as the number is
set up, the chat belongs to whoever started it, and someone else's customer stays theirs."""

from typing import Any

from tests.conftest import Mailbox
from tests.test_customer_chats import Number, _rep, _rotate, number  # noqa: F401


async def _start(number: Number, headers: dict[str, str], **body: Any) -> Any:
    return await number.client.post("/v1/whatsapp/conversations/start", headers=headers, json=body)


async def _lead(number: Number, headers: dict[str, str], lead_id: str) -> dict[str, Any]:
    got = await number.client.get(f"/v1/leads/{lead_id}", headers=headers)
    assert got.status_code == 200, got.text
    return dict(got.json())


async def test_a_number_becomes_a_customer_a_lead_and_my_chat(number: Number) -> None:
    owner = number.owner.headers
    started = await _start(
        number, owner, phone="98000 11223", name="  Asha   Rao ", requirement="20 chairs"
    )
    assert started.status_code == 200, started.text
    body = started.json()
    chat = body["chat"]
    assert body["leadCreated"] is True
    assert chat["phone"] == "+919800011223" and chat["name"] == "Asha Rao"
    me = (await number.client.get("/v1/me", headers=owner)).json()["user"]["id"]
    assert chat["assignedUserId"] == me
    lead = await _lead(number, owner, chat["leadId"])
    assert lead["ownerId"] == me and lead["source"] == "whatsapp" and lead["stage"] == "new"
    assert lead["requirement"] == "20 chairs" and lead["crmId"] == chat["crmId"]
    rows = await number.timeline(owner, chat["id"])
    assert any(r["body"].endswith("started this chat and a new lead") for r in rows)

    # Nothing goes to the customer until someone writes; on WhatsApp that is a template.
    assert number.sent == []
    text = await number.client.post(
        f"/v1/whatsapp/conversations/{chat['id']}/messages",
        headers={**owner, "Idempotency-Key": "start-1"},
        json={"kind": "text", "body": "Hello"},
    )
    assert text.status_code == 422 and text.json()["error"]["code"] == "template_required"

    # The same number again opens the same chat and lead, with no duplicate.
    again = await _start(number, owner, phone="+91 98000 11223")
    assert again.status_code == 200, again.text
    assert again.json()["leadCreated"] is False
    assert again.json()["chat"]["id"] == chat["id"]
    assert again.json()["chat"]["leadId"] == chat["leadId"]
    count = await number.sql(
        "SELECT count(*) FROM leads WHERE tenant_id = :t", t=number.owner.tenant_id
    )
    assert count[0] == 1
    # Reopening it adds nothing to the timeline.
    assert len(await number.timeline(owner, chat["id"])) == len(rows)


async def test_bad_numbers_and_unknown_workspaces_are_refused(number: Number) -> None:
    owner = number.owner.headers
    bad = await _start(number, owner, phone="12345")
    assert bad.status_code == 422 and "country code" in bad.json()["error"]["message"]
    empty = await _start(number, owner, phone="")
    assert empty.status_code == 422 and empty.json()["error"]["code"] == "phone_required"
    unknown = await _start(number, owner, phone="9800011224", crmId="999999")
    assert unknown.status_code == 404
    leads = await number.sql(
        "SELECT count(*) FROM leads WHERE tenant_id = :t", t=number.owner.tenant_id
    )
    assert leads[0] == 0


async def test_someone_elses_customer_stays_theirs(number: Number, mailbox: Mailbox) -> None:
    neha, neha_id = await _rep(number, mailbox, "neha@example.com")
    amit, _ = await _rep(number, mailbox, "amit@example.com")
    await _rotate(number, neha_id)
    await number.customer_says("919800022334", "Do you deliver to Pune?")
    theirs = await number.chat(number.owner.headers, "919800022334")
    assert theirs["assignedUserId"] == str(neha_id)

    taken = await _start(number, amit, phone="9800022334")
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "customer_taken"
    assert "Ask them, or a manager" in taken.json()["error"]["message"]

    # Neha (and the owner, who sees everything) reopen the same chat; it stays with Neha.
    hers = await _start(number, neha, phone="9800022334")
    assert hers.status_code == 200, hers.text
    assert hers.json()["chat"]["id"] == theirs["id"] and hers.json()["leadCreated"] is False
    seen = await _start(number, number.owner.headers, phone="9800022334")
    assert seen.json()["chat"]["assignedUserId"] == str(neha_id)


async def test_a_closed_lead_gets_a_new_enquiry_or_is_reopened(number: Number) -> None:
    owner = number.owner.headers
    first = (await _start(number, owner, phone="9800033445")).json()["chat"]
    await number.sql(
        "UPDATE leads SET stage = 'lost', lost_category = 'price', lost_at = now() WHERE id = :i",
        i=int(first["leadId"]),
    )
    second = (await _start(number, owner, phone="9800033445")).json()
    assert second["leadCreated"] is True and second["chat"]["leadId"] != first["leadId"]
    assert second["chat"]["id"] == first["id"]  # one chat per customer and number
    lines = [r["body"] for r in await number.timeline(owner, first["id"]) if "started" in r["body"]]
    assert len(lines) == 2 and lines[-1].endswith("started a new enquiry")

    await number.sql(
        "UPDATE leads SET stage = 'won' WHERE id = :i", i=int(second["chat"]["leadId"])
    )
    await number.sql(
        "UPDATE whatsapp_connections SET closed_lead_rule = 'reopen' WHERE tenant_id = :t",
        t=number.owner.tenant_id,
    )
    third = (await _start(number, owner, phone="9800033445")).json()
    assert third["leadCreated"] is False and third["chat"]["leadId"] == second["chat"]["leadId"]
