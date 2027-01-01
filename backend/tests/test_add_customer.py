import httpx

from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup


def _key(value: str) -> dict[str, str]:
    return {"Idempotency-Key": value}


async def test_a_customer_added_by_hand_is_listed_with_its_tags_and_gst_profile(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    tag = await client.post(
        "/v1/tags", headers=owner.headers, json={"name": "Wholesale", "color": "#3b82f6"}
    )
    assert tag.status_code == 201, tag.text
    body = {
        "name": "Sharma Hardware",
        "phone": "98111 22334",
        "email": "Accounts@Sharma.example",
        "company": "Sharma Hardware Pvt Ltd",
        "tagIds": [tag.json()["id"]],
        "gstin": "27aapfu0939f1zv",
        "paymentTerms": "30 days",
    }
    created = await client.post(
        "/v1/customers", headers={**owner.headers, **_key("cust-1")}, json=body
    )
    assert created.status_code == 201, created.text
    customer = created.json()
    assert customer["name"] == "Sharma Hardware"
    assert customer["phone"] == "+919811122334"
    assert customer["email"] == "accounts@sharma.example"
    assert customer["gstin"] == "27AAPFU0939F1ZV" and customer["billingOn"] == "company"
    assert customer["paymentTerms"] == "30 days"

    listed = (await client.get("/v1/customers", headers=owner.headers)).json()
    assert [row["contactId"] for row in listed] == [customer["id"]]
    row = listed[0]
    assert row["ownerId"] == str(owner.user_id)
    assert [t["name"] for t in row["tags"]] == ["Wholesale"]


async def test_a_retry_with_the_same_key_returns_the_same_customer(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    body = {"name": "Ravi Kumar", "phone": "9123456780"}
    first = await client.post("/v1/customers", headers={**owner.headers, **_key("k-1")}, json=body)
    again = await client.post("/v1/customers", headers={**owner.headers, **_key("k-1")}, json=body)
    assert first.status_code == 201, first.text
    assert again.status_code == 200, again.text
    assert again.json()["id"] == first.json()["id"]
    assert len((await client.get("/v1/customers", headers=owner.headers)).json()) == 1


async def test_a_known_mobile_or_email_points_to_the_existing_customer(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    first = await client.post(
        "/v1/customers",
        headers={**owner.headers, **_key("a")},
        json={"name": "Meera Iyer", "phone": "+91 90000 00001", "email": "meera@example.com"},
    )
    assert first.status_code == 201, first.text
    for other in ({"phone": "9000000001"}, {"email": "MEERA@example.com"}):
        again = await client.post(
            "/v1/customers",
            headers={**owner.headers, **_key(f"b-{sorted(other)[0]}")},
            json={"name": "Meera I", **other},
        )
        assert again.status_code == 409, again.text
        error = again.json()["error"]
        assert error["code"] == "customer_exists"
        assert error["detail"]["contactId"] == first.json()["id"]
    assert len((await client.get("/v1/customers", headers=owner.headers)).json()) == 1


async def test_another_reps_customer_is_not_shown_to_a_rep(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    made = await client.post(
        "/v1/customers",
        headers={**owner.headers, **_key("o")},
        json={"name": "Owner's customer", "phone": "9000000002"},
    )
    assert made.status_code == 201, made.text
    taken = await client.post(
        "/v1/customers",
        headers={**rep, **_key("r")},
        json={"name": "Copy", "phone": "9000000002"},
    )
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "customer_taken"
    assert "detail" not in taken.json()["error"]


async def test_reps_add_for_themselves_and_managers_pick_the_owner(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    people = (await client.get("/v1/members/directory", headers=owner.headers)).json()
    rep_id = next(str(p["user_id"]) for p in people if p["name"] == "Member")

    # The list offered is who the server takes: the whole company for the owner, only oneself here.
    everyone = (await client.get("/v1/crm/people", headers=owner.headers)).json()
    assert {p["user_id"] for p in everyone} == {str(owner.user_id), rep_id}
    only_self = (await client.get("/v1/crm/people", headers=rep)).json()
    assert [p["user_id"] for p in only_self] == [rep_id]

    refused = await client.post(
        "/v1/customers",
        headers={**rep, **_key("r1")},
        json={"name": "For the boss", "phone": "9000000003", "ownerId": str(owner.user_id)},
    )
    assert refused.status_code == 403

    given = await client.post(
        "/v1/customers",
        headers={**owner.headers, **_key("o1")},
        json={"name": "For the rep", "phone": "9000000004", "ownerId": rep_id},
    )
    assert given.status_code == 201, given.text
    rows = (await client.get("/v1/customers", headers=rep)).json()
    assert [(r["name"], r["ownerId"]) for r in rows] == [("For the rep", rep_id)]


async def test_a_read_only_role_cannot_add_a_customer(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    viewer = await accept_new(client, await invite(client, mailbox, owner, "view@example.com"))
    role = await client.post(
        "/v1/roles",
        headers=owner.headers,
        json={"name": "Viewers", "permissions": ["leads:read_own"]},
    )
    assert role.status_code == 201, role.text
    members = (await client.get("/v1/members", headers=owner.headers)).json()
    member_id = next(m["id"] for m in members if m["email"] == "view@example.com")
    moved = await client.patch(
        f"/v1/members/{member_id}", headers=owner.headers, json={"role": "Viewers"}
    )
    assert moved.status_code == 200, moved.text
    refused = await client.post(
        "/v1/customers",
        headers={**viewer, **_key("v")},
        json={"name": "Not allowed", "phone": "9000000005"},
    )
    assert refused.status_code == 403
    assert (await client.get("/v1/customers", headers=owner.headers)).json() == []


async def test_a_customer_needs_a_name_and_a_way_to_reach_them(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    headers = owner.headers
    no_reach = await client.post(
        "/v1/customers", headers={**headers, **_key("n1")}, json={"name": "Nobody"}
    )
    assert no_reach.status_code == 422
    assert no_reach.json()["error"]["code"] == "missing_contact_identity"
    bad_phone = await client.post(
        "/v1/customers", headers={**headers, **_key("n2")}, json={"name": "Bad", "phone": "12"}
    )
    assert bad_phone.status_code == 422
    assert bad_phone.json()["error"]["code"] == "invalid_phone"
    no_name = await client.post(
        "/v1/customers",
        headers={**headers, **_key("n3")},
        json={"name": " ", "phone": "9000000006"},
    )
    assert no_name.status_code == 422
    gstin_alone = await client.post(
        "/v1/customers",
        headers={**headers, **_key("n4")},
        json={"name": "Individual", "phone": "9000000007", "gstin": "27AAPFU0939F1ZV"},
    )
    assert gstin_alone.status_code == 422
    assert gstin_alone.json()["error"]["code"] == "gstin_needs_company"
    assert (await client.get("/v1/customers", headers=headers)).json() == []
