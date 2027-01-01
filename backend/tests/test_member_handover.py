"""Somebody leaves: what they had open goes to a colleague, or those in charge are told."""

import asyncio

import httpx

from tests.conftest import Mailbox
from tests.helpers import PASSWORD, Account, accept_new, invite, signup

NOTHING = {"leads": 0, "deals": 0, "tasks": 0, "quotes": 0, "chats": 0, "tickets": 0}


async def _people(client: httpx.AsyncClient, owner: Account) -> dict[str, dict[str, str]]:
    rows = (await client.get("/v1/members", headers=owner.headers)).json()
    return {row["email"]: row for row in rows}


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], name: str, phone: str) -> str:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": f"lead-{phone}"},
        json={"name": name, "phone": phone},
    )
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


async def _leaver(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> tuple[Account, dict[str, str], dict[str, str], dict[str, dict[str, str]]]:
    """An owner, a leaver with a lead, a won and an open deal, a task and a ticket, a colleague."""
    owner = await signup(client, mailbox)
    ravi = await accept_new(client, await invite(client, mailbox, owner, "ravi@example.com"))
    meera = await accept_new(client, await invite(client, mailbox, owner, "meera@example.com"))
    people = await _people(client, owner)
    await _lead(client, ravi, "Open lead", "9123456780")
    for name, phone, stage in (
        ("Open deal", "9123456781", "new"),
        ("Won deal", "9123456782", "won"),
    ):
        lead = await _lead(client, ravi, name, phone)
        deal = await client.post(
            f"/v1/leads/{lead}/deal",
            headers=ravi,
            json={"name": name, "amount": "1000", "stage": stage},
        )
        assert deal.status_code in (200, 201), deal.text
    task = await client.post(
        "/v1/activities",
        headers=ravi,
        json={"kind": "task", "subject": "Send samples", "dueAt": "2030-01-02T10:00:00Z"},
    )
    assert task.status_code == 201, task.text
    ticket = await client.post(
        "/v1/support/tickets",
        headers=owner.headers,
        json={"external_key": "t-1", "number": "#1", "subject": "Torn box", "priority": "high"},
    )
    assert ticket.status_code == 201, ticket.text
    await client.post(
        "/v1/support/tickets/t-1/assign",
        headers=owner.headers,
        json={"assignee": people["ravi@example.com"]["user_id"]},
    )
    return owner, ravi, meera, people


async def _bell(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    shown = await client.get("/v1/notifications", headers=headers)
    assert shown.status_code == 200, shown.text
    return shown.text


async def test_switching_off_hands_open_work_over_and_tells_the_new_owner(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, ravi, meera, people = await _leaver(client, mailbox)
    member, taker = people["ravi@example.com"], people["meera@example.com"]
    url = f"/v1/members/{member['id']}"
    assert (await client.get(f"{url}/work", headers=ravi)).status_code == 403
    work = (await client.get(f"{url}/work", headers=owner.headers)).json()
    assert work == {**NOTHING, "leads": 2, "deals": 1, "tasks": 1, "tickets": 1}

    # Not to themselves, and not while they can still sign in.
    for body in (
        {"status": "disabled", "handover_to": int(member["id"])},
        {"handover_to": int(taker["id"])},
    ):
        refused = await client.patch(url, headers=owner.headers, json=body)
        assert refused.status_code == 422, refused.text
    assert (await _people(client, owner))["ravi@example.com"]["status"] == "active"

    done = await client.patch(
        url, headers=owner.headers, json={"status": "disabled", "handover_to": int(taker["id"])}
    )
    assert done.status_code == 200 and done.json()["status"] == "disabled", done.text
    assert (await client.get(f"{url}/work", headers=owner.headers)).json() == NOTHING
    mine = (await client.get("/v1/leads", headers=meera)).json()
    assert {row["contactName"] for row in mine} == {"Open lead", "Open deal"}
    # The sale he made stays his.
    everyone = (await client.get("/v1/leads", headers=owner.headers)).json()
    won = next(row for row in everyone if row["contactName"] == "Won deal")
    assert won["ownerId"] == member["user_id"]
    assert "handed you 2 leads, 1 deal, 1 task and 1 ticket" in await _bell(client, meera)
    log = (await client.get("/v1/audit/events?area=people", headers=owner.headers)).json()
    assert "Handed what Member had open to Member" in log["events"][0]["what"]


async def test_switching_off_without_a_new_owner_tells_the_manager_once_and_can_be_done_later(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, _ravi, meera, people = await _leaver(client, mailbox)
    member, manager = people["ravi@example.com"], people["meera@example.com"]
    url = f"/v1/members/{member['id']}"
    for body in (
        {"manager_id": int(manager["id"])},
        {"status": "disabled"},
        {"status": "disabled"},
    ):
        saved = await client.patch(url, headers=owner.headers, json=body)
        assert saved.status_code == 200, saved.text
    assert (await _bell(client, meera)).count("can no longer sign in and still has 2 leads") == 1
    later = await client.patch(url, headers=owner.headers, json={"handover_to": int(manager["id"])})
    assert later.status_code == 200, later.text
    assert (await client.get(f"{url}/work", headers=owner.headers)).json() == NOTHING


async def test_inviting_while_the_same_person_signs_in_never_deadlocks(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)

    async def one(i: int) -> int:
        if i % 2:
            answer = await client.post(
                "/v1/invitations",
                headers=owner.headers,
                json={"email": f"person{i}@example.com", "role": "agent"},
            )
        else:
            answer = await client.post(
                "/v1/auth/login", json={"email": owner.email, "password": PASSWORD}
            )
        return answer.status_code

    codes = await asyncio.gather(*[one(i) for i in range(12)])
    assert not [code for code in codes if code >= 500], codes


async def test_a_cut_short_invitation_link_says_what_to_do(client: httpx.AsyncClient) -> None:
    answer = await client.get("/v1/invitations/wrong")
    assert answer.status_code == 422
    assert "ask for a new one" in answer.json()["error"]["message"]


async def test_sending_marketing_is_not_offered_as_a_permission(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    offered = (await client.get("/v1/roles/permissions", headers=owner.headers)).json()
    assert "messages:send_marketing" not in offered["permissions"]
