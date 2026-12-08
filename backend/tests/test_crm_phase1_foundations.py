"""Phase 1 foundations from the CRM & Sales readiness audit (docs/plans/crm-sales-readiness.md).

One access scope everywhere, keyset paging that agrees with the sort, the company clock, won dated
by won_at, goals as the only targets, and a validated pipeline.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup


@pytest.fixture(autouse=True)
async def _clean_goals(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """The shared clean-up deletes companies but not goals, which point at them."""
    yield
    async with admin_engine.begin() as db:
        await db.execute(text("DELETE FROM goals"))


async def _lead(client: httpx.AsyncClient, headers: dict[str, str], key: str, phone: str) -> dict:
    created = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": key},
        json={"name": f"Lead {key}", "phone": phone, "source": "manual"},
    )
    assert created.status_code == 201, created.text
    return created.json()


async def _deal(client: httpx.AsyncClient, headers: dict[str, str], lead_id: str) -> dict:
    made = await client.post(
        f"/v1/leads/{lead_id}/deal",
        headers=headers,
        json={"name": "Order", "amount": "50000", "stage": "qualified"},
    )
    assert made.status_code == 200, made.text
    return made.json()


async def _team(client: httpx.AsyncClient, mailbox: Mailbox) -> tuple[Account, dict[str, str]]:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    return owner, rep


async def test_a_rep_sees_only_their_own_records_everywhere(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, rep = await _team(client, mailbox)
    theirs = await _lead(client, owner.headers, "owner-1", "9000000101")
    mine = await _lead(client, rep, "rep-1", "9000000102")
    deal = await _deal(client, owner.headers, theirs["id"])

    listed = (await client.get("/v1/leads", headers=rep)).json()
    assert [lead["id"] for lead in listed] == [mine["id"]]

    for path in (
        f"/v1/leads/{theirs['id']}/events",
        f"/v1/leads/{theirs['id']}/score",
        f"/v1/leads/{theirs['id']}/tags",
        f"/v1/leads/{theirs['id']}/detail",
        f"/v1/deals/{deal['id']}/items",
    ):
        assert (await client.get(path, headers=rep)).status_code == 404, path

    added = await client.post(
        f"/v1/deals/{deal['id']}/items",
        headers=rep,
        json={"description": "Sneaky line", "quantity": 1, "unitPrice": "1"},
    )
    assert added.status_code in (404, 422)

    customers = (await client.get("/v1/customers", headers=rep)).json()
    assert [c["contactId"] for c in customers] == [mine["customerId"]]

    rep_stats = (await client.get("/v1/crm/analytics/summary", headers=rep)).json()
    owner_stats = (await client.get("/v1/crm/analytics/summary", headers=owner.headers)).json()
    assert rep_stats["current"]["leadsIn"] == 1 and rep_stats["now"]["openDeals"] == 0
    assert owner_stats["current"]["leadsIn"] == 2 and owner_stats["now"]["openDeals"] == 1

    assert (await client.get("/v1/leads/summary", headers=rep)).json()["total"] == 1
    assert (await client.get("/v1/customers/summary", headers=rep)).json()["total"] == 1


async def test_lists_page_without_repeats_in_every_sort(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    ids = {
        (await _lead(client, owner.headers, f"p-{i}", f"90000002{i:02d}"))["id"] for i in range(7)
    }
    for sort in ("", "&sort=oldest", "&sort=last_activity", "&sort=follow_up"):
        seen: list[str] = []
        after = "0"
        for _ in range(10):
            page = (
                await client.get(f"/v1/leads?limit=3&after_id={after}{sort}", headers=owner.headers)
            ).json()
            if not page:
                break
            seen += [lead["id"] for lead in page]
            after = page[-1]["id"]
        assert sorted(seen) == sorted(ids), sort

    customers: list[str] = []
    after = "0"
    for _ in range(10):
        page = (
            await client.get(f"/v1/customers?limit=3&after_id={after}", headers=owner.headers)
        ).json()
        if not page:
            break
        customers += [c["contactId"] for c in page]
        after = page[-1]["contactId"]
    assert len(customers) == len(set(customers)) == 7


async def test_an_unknown_workspace_is_not_found_not_zero(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    for path in ("/v1/leads", "/v1/customers", "/v1/deals", "/v1/crm/analytics/summary"):
        response = await client.get(f"{path}?crm_id=999999", headers=owner.headers)
        assert response.status_code == 404, path


async def test_won_is_dated_by_when_it_was_won(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    lead = await _lead(client, owner.headers, "won-1", "9000000301")
    deal = await _deal(client, owner.headers, lead["id"])
    body = {"name": "Order", "amount": "50000", "stage": "won", "version": deal["version"]}
    won = await client.put(f"/v1/deals/{deal['id']}", headers=owner.headers, json=body)
    assert won.status_code == 200, won.text
    stats = (await client.get("/v1/crm/analytics/summary", headers=owner.headers)).json()
    assert stats["current"]["dealsWon"] == 1

    # Won two months ago, edited today: not this month's win.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE deals SET won_at = now() - interval '62 days', updated_at = now()")
        )
    stats = (await client.get("/v1/crm/analytics/summary", headers=owner.headers)).json()
    assert stats["current"]["dealsWon"] == 0


async def test_targets_are_goals_set_by_managers_and_never_double_counted(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, rep = await _team(client, mailbox)
    period = "2026-12"
    refused = await client.post(
        "/v1/targets", headers=rep, json={"period": period, "targetAmount": "100"}
    )
    assert refused.status_code == 403

    company = await client.post(
        "/v1/targets", headers=owner.headers, json={"period": period, "targetAmount": "100000"}
    )
    assert company.status_code == 201, company.text
    person = await client.post(
        "/v1/targets",
        headers=owner.headers,
        json={"period": period, "targetAmount": "40000", "ownerId": str(owner.user_id)},
    )
    assert person.status_code == 201, person.text

    forecast = (await client.get(f"/v1/forecast?period={period}", headers=owner.headers)).json()
    assert forecast["targetAmount"] == "100000.00"


async def test_with_no_company_goal_the_company_target_is_the_sum_of_its_peoples_goals(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """An owner whose people have goals sees their total, not "not set", on Forecast and
    Sales Analytics alike; each person still sees only their own."""
    from datetime import date

    owner, rep = await _team(client, mailbox)
    rep_id = (await client.get("/v1/me", headers=rep)).json()["user"]["id"]
    period = date.today().strftime("%Y-%m")
    for who, amount in ((str(owner.user_id), "400000"), (rep_id, "600000")):
        made = await client.post(
            "/v1/targets",
            headers=owner.headers,
            json={"period": period, "targetAmount": amount, "ownerId": who},
        )
        assert made.status_code == 201, made.text

    forecast = (await client.get(f"/v1/forecast?period={period}", headers=owner.headers)).json()
    assert (forecast["targetAmount"], forecast["targetOf"]) == ("1000000.00", "people")
    analytics = (await client.get("/v1/crm/analytics/target", headers=owner.headers)).json()
    assert (analytics["target"], analytics["targetOf"]) == ("1000000.00", "people")

    mine = (await client.get(f"/v1/forecast?period={period}", headers=rep)).json()
    assert (mine["targetAmount"], mine["targetOf"]) == ("600000.00", "person")
    mine = (await client.get("/v1/crm/analytics/target", headers=rep)).json()
    assert (mine["target"], mine["targetOf"]) == ("600000.00", "person")

    # A company goal, once set, is the company's target; the people's goals are not added to it.
    company = await client.post(
        "/v1/targets", headers=owner.headers, json={"period": period, "targetAmount": "900000"}
    )
    assert company.status_code == 201, company.text
    forecast = (await client.get(f"/v1/forecast?period={period}", headers=owner.headers)).json()
    assert (forecast["targetAmount"], forecast["targetOf"]) == ("900000.00", "company")
    analytics = (await client.get("/v1/crm/analytics/target", headers=owner.headers)).json()
    assert (analytics["target"], analytics["targetOf"]) == ("900000.00", "company")


async def test_the_pipeline_is_validated_and_deals_stay_inside_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    workspaces = (await client.get("/v1/crm-workspaces", headers=owner.headers)).json()
    crm_id = workspaces[0]["id"]
    no_lost = [{"key": "new", "label": "New", "probability": 10}, {"key": "won", "label": "Won"}]
    bad = await client.patch(
        f"/v1/crm-workspaces/{crm_id}", headers=owner.headers, json={"pipelineStages": no_lost}
    )
    assert bad.status_code == 422

    lead = await _lead(client, owner.headers, "stage-1", "9000000401")
    made = await client.post(
        f"/v1/leads/{lead['id']}/deal",
        headers=owner.headers,
        json={"name": "Order", "amount": "100", "stage": "contacted"},
    )
    assert made.status_code == 422
    assert made.json()["error"]["code"] == "invalid_stage"


async def test_only_managers_give_tasks_to_others(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, rep = await _team(client, mailbox)
    lead = await _lead(client, rep, "task-1", "9000000501")
    to_owner = await client.post(
        "/v1/activities",
        headers=rep,
        json={
            "kind": "task",
            "subject": "Do my work",
            "contactId": lead["customerId"],
            "assignedTo": str(owner.user_id),
        },
    )
    assert to_owner.status_code == 403

    stranger = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={"kind": "task", "subject": "Nobody", "assignedTo": "999999"},
    )
    assert stranger.status_code == 422
    assert stranger.json()["error"]["code"] == "not_in_company"


async def test_the_forecast_permissions_of_a_role_are_enforced(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, rep = await _team(client, mailbox)

    async def deal(headers: dict[str, str], key: str, phone: str) -> dict:
        made = await client.post(
            f"/v1/leads/{(await _lead(client, headers, key, phone))['id']}/deal",
            headers=headers,
            json={
                "name": "Order",
                "amount": "50000",
                "stage": "qualified",
                "expectedCloseAt": "2026-12-20",
            },
        )
        assert made.status_code == 200, made.text
        return made.json()

    rep_deal = await deal(rep, "fc-rep", "9000003001")
    await deal(owner.headers, "fc-own", "9000003002")

    async def member(email: str, role: str, permissions: list[str]) -> dict[str, str]:
        made = await client.post(
            "/v1/roles", headers=owner.headers, json={"name": role, "permissions": permissions}
        )
        assert made.status_code == 201, made.text
        headers = await accept_new(client, await invite(client, mailbox, owner, email))
        members = (await client.get("/v1/members", headers=owner.headers)).json()
        member_id = next(m["id"] for m in members if m["email"] == email)
        moved = await client.patch(
            f"/v1/members/{member_id}", headers=owner.headers, json={"role": role}
        )
        assert moved.status_code == 200, moved.text
        return headers

    none = await member("none@example.com", "No forecast", ["leads:read_own", "leads:write"])
    own = await member(
        "own@example.com", "Own forecast", ["leads:read_all", "leads:write", "forecast:submit"]
    )
    for path in ("/v1/forecast?period=2026-12", "/v1/forecast/reps?period=2026-12"):
        assert (await client.get(path, headers=none)).status_code == 403, path
        assert (await client.get(path, headers=rep)).status_code == 200, path
    # Without "See every forecast", only their own figures, though they see every lead.
    mine = (await client.get("/v1/forecast?period=2026-12", headers=own)).json()
    every = (await client.get("/v1/forecast?period=2026-12", headers=owner.headers)).json()
    assert mine["weightedPipeline"] == "0.00" != every["weightedPipeline"], (mine, every)

    # Choosing another person's deal's category needs "Adjust the team's forecast"; one's own,
    # "Submit their own forecast". Sending it unchanged needs neither.
    def body(category: str) -> dict[str, object]:
        return {
            "name": "Order",
            "amount": "50000",
            "stage": "qualified",
            "expectedCloseAt": "2026-12-20",
            "version": rep_deal["version"],
            "forecastCategory": category,
        }

    path = f"/v1/deals/{rep_deal['id']}"
    refused = await client.put(path, headers=own, json=body("commit"))
    assert refused.status_code == 403 and "other people's deals" in refused.text
    unchanged = await client.put(path, headers=own, json=body("auto"))
    assert unchanged.status_code == 200, unchanged.text
    rep_deal["version"] = unchanged.json()["version"]
    assert (await client.put(path, headers=rep, json=body("commit"))).status_code == 200
