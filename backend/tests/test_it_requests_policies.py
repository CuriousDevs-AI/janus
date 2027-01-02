import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

REQUESTS = "/v1/it/software-requests"
POLICY = {
    "name": "Laptop policy",
    "version": "1.0",
    "effective_on": "2027-01-01",
    "body": "Lock your laptop when you leave your desk.",
}


async def _people(client: httpx.AsyncClient, mailbox: Mailbox):
    owner = await signup(client, mailbox)
    others = [
        await accept_new(client, await invite(client, mailbox, owner, f"{n}@example.com", role=r))
        for n, r in (("second", "owner"), ("third", "owner"), ("sneha", "agent"))
    ]
    return owner, *others


async def _ask(client: httpx.AsyncClient, headers: dict[str, str], who: object) -> dict:
    made = await client.post(
        REQUESTS,
        headers=headers,
        json={"requester_id": str(who), "software": "Figma", "reason": "Design work"},
    )
    assert made.status_code == 201, made.text
    return made.json()


async def test_the_asker_never_approves_and_two_people_do(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, second, third, sneha = await _people(client, mailbox)
    asked = await _ask(client, owner.headers, owner.user_id)
    assert asked["number"] == "SW-1001" and asked["blocked"]
    url = f"{REQUESTS}/{asked['id']}"

    async def decide(headers: dict[str, str], approve: bool = True) -> httpx.Response:
        return await client.post(f"{url}/decision", headers=headers, json={"approve": approve})

    assert (await decide(sneha)).status_code == 403
    for approve in (True, False):
        own = await decide(owner.headers, approve)
        assert own.status_code == 403 and own.json()["error"]["code"] == "self_decision"
    first = await decide(second)
    assert first.status_code == 200 and first.json()["status"] == "manager_approved"
    both = await decide(second)
    assert both.status_code == 403 and both.json()["error"]["code"] == "self_decision"
    early = await client.post(f"{url}/provision", headers=third)
    assert early.status_code == 409
    done = (await decide(third)).json()
    assert done["status"] == "it_approved" and done["manager"] and done["it"]
    assert (await decide(third)).status_code == 409
    given = await client.post(f"{url}/provision", headers=third)
    assert given.status_code == 200 and given.json()["status"] == "provisioned"


async def test_requests_from_before_are_judged_by_name(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, _, _, _ = await _people(client, mailbox)
    asked = await _ask(client, owner.headers, owner.user_id)
    async with admin_engine.begin() as admin:
        await admin.execute(
            text("UPDATE it_software_requests SET requester_id = NULL, raised_by_id = NULL")
        )
    url = f"{REQUESTS}/{asked['id']}/decision"
    own = await client.post(url, headers=owner.headers, json={"approve": True})
    assert own.status_code == 403


async def test_everyone_acknowledges_a_policy_for_themselves_only(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, second, _, sneha = await _people(client, mailbox)
    assert (await client.post("/v1/it/policies", headers=sneha, json=POLICY)).status_code == 403
    made = await client.post("/v1/it/policies", headers=owner.headers, json=POLICY)
    assert made.status_code == 201, made.text
    url = f"/v1/it/policies/{made.json()['id']}/acknowledge"

    # Another name sent with it changes nothing: it is the person signed in who read it.
    for _ in range(2):
        mine = await client.post(url, headers=sneha, json={"name": "Someone Else"})
        assert mine.status_code == 200 and mine.json()["mine"]
        assert mine.json()["acknowledged"] == []
    seen = (await client.get("/v1/it/policies", headers=second)).json()[0]
    assert seen["mine"] is None and len(seen["acknowledged"]) == 1

    async with admin_engine.connect() as admin:
        row = (
            await admin.execute(
                text(
                    "SELECT u.email, a.name = u.name AS named FROM it_policy_acknowledgements a"
                    " JOIN users u ON u.id = a.user_id"
                )
            )
        ).one()
        logged = await admin.scalar(
            text("SELECT count(*) FROM audit_log WHERE action = 'it.policy_acknowledged'")
        )
    assert row.email == "sneha@example.com" and row.named and logged == 1
