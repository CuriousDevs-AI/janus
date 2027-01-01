"""The company profile is one record (tenant + registration) with one rename rule, and its
locations are typed rows with checked GSTINs."""

import httpx
from sqlalchemy import text

from janus_api.core.db import session_factory
from janus_api.core.tenancy import set_context
from janus_api.org.gstin import check_character, problem
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup

VALID = "27AAPFU0939F1ZV"  # Maharashtra
KARNATAKA = "29AAGCB7383J1Z4"


def test_gstin_checks_shape_state_and_check_character() -> None:
    assert problem(VALID) is None and problem(KARNATAKA) is None
    assert check_character(VALID[:14]) == "V"
    assert "15 characters" in (problem("27AAPFU0939F1Z") or "")
    assert "shape" in (problem("27AAPFU0939F1AV") or "")
    assert "not a GST state code" in (problem("99AAPFU0939F1ZV") or "")
    assert "last character" in (problem("27AAPFU0939F1ZX") or "")
    assert "Maharashtra (27), not Karnataka" in (problem(VALID, "29") or "")


async def test_owner_renames_admin_edits_the_rest_in_one_record(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(client, await invite(client, mailbox, owner, "a@example.com", "admin"))
    agent = await accept_new(client, await invite(client, mailbox, owner, "g@example.com"))

    mine = (await client.get("/v1/organization/profile", headers=owner.headers)).json()
    assert mine["canRename"] and mine["canEdit"] and mine["name"] == "Mumbai Traders"
    # Nothing saved yet names each missing detail; saving another field leaves the same list.
    unsaved = ["Entity type (private limited, LLP, partnership…)", "PAN"]
    assert mine["missing"] == unsaved
    city = await client.patch(
        "/v1/organization/profile", headers=owner.headers, json={"registration": {"city": "Pune"}}
    )
    assert city.status_code == 200, city.text
    assert city.json()["missing"] == unsaved
    theirs = (await client.get("/v1/organization/profile", headers=admin)).json()
    assert theirs["canEdit"] and not theirs["canRename"]
    # Someone who does not manage settings sees who the company is, not its tax details.
    seen = (await client.get("/v1/organization/profile", headers=agent)).json()
    assert seen["registration"] is None and not seen["canEdit"]
    assert (
        await client.patch("/v1/organization/profile", headers=agent, json={"country": "India"})
    ).status_code == 403

    # The admin cannot rename, by any of the three ways a name can be sent.
    for path, body in (
        ("/v1/organization/profile", {"name": "Admin Co"}),
        ("/v1/organization/profile", {"industry": "Retail"}),
        ("/v1/tenant", {"name": "Admin Co"}),
        ("/v1/business/setup", {"businessName": "Admin Co"}),
    ):
        refused = await client.patch(path, headers=admin, json=body)
        assert refused.status_code == 403, (path, refused.text)
        assert refused.json()["error"]["code"] == "owner_only"
    # Sending the name unchanged is not a rename.
    same = await client.patch(
        "/v1/organization/profile",
        headers=admin,
        json={
            "name": "Mumbai Traders",
            "fiscalYearStart": "04-01",
            "registration": {
                "legalName": "Mumbai Traders Private Limited",
                "entityType": "pvt_ltd",
                "pan": "aapfu0939f",
                "email": "accounts@mumbaitraders.in",
                "phone": "+91 22 4000 1000",
                "registeredAddress": "12 Marine Drive, Mumbai",
                "city": "Mumbai",
                "state": "Maharashtra",
                "directors": [{"name": "Asha Rao", "din": "01234567"}],
            },
        },
    )
    assert same.status_code == 200, same.text
    reg = same.json()["registration"]
    assert reg["pan"] == "AAPFU0939F" and reg["legalName"] == "Mumbai Traders Private Limited"
    assert not any(text.startswith("PAN") for text in same.json()["missing"])
    bad = await client.patch(
        "/v1/organization/profile", headers=admin, json={"registration": {"pan": "12345"}}
    )
    assert bad.status_code == 422
    assert (
        await client.patch("/v1/organization/profile", headers=admin, json={"timezone": "Mars/X"})
    ).status_code == 422

    renamed = await client.patch(
        "/v1/organization/profile",
        headers=owner.headers,
        json={"name": "Mumbai Traders LLP", "industry": "Trading", "businessModel": "trading"},
    )
    assert renamed.status_code == 200, renamed.text

    # The Portfolio reads the same record.
    company = (await client.get("/v1/portfolio/summary", headers=owner.headers)).json()[
        "companies"
    ][0]
    assert company["name"] == "Mumbai Traders LLP"
    assert company["registration"]["legalName"] == "Mumbai Traders Private Limited"
    assert company["registration"]["email"] == "accounts@mumbaitraders.in"
    assert company["registration"]["directors"][0]["name"] == "Asha Rao"

    audit = (await client.get("/v1/audit/events?area=settings", headers=owner.headers)).json()[
        "events"
    ]
    words = [event["what"] for event in audit]
    assert "Renamed the company" in words and "Updated the company profile" in words


async def test_locations_are_typed_checked_and_kept_per_company(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    other = await signup(client, mailbox, "other@example.com")
    agent = await accept_new(client, await invite(client, mailbox, owner, "g@example.com"))
    url = "/v1/organization/locations"

    head = await client.post(
        url,
        headers=owner.headers,
        json={"name": "Head office", "kind": "office", "gstin": VALID.lower(), "primary": True},
    )
    assert head.status_code == 201, head.text
    assert head.json()["id"] == 1 and head.json()["stateCode"] == "27"
    assert head.json()["state"] == "Maharashtra" and head.json()["primary"]

    for body, code in (
        ({"name": "X", "kind": "shop"}, 422),
        ({"name": "X", "kind": "branch", "gstin": "27AAPFU0939F1ZX"}, 422),
        ({"name": "X", "kind": "branch", "gstin": VALID, "stateCode": "29"}, 422),
        ({"name": "X", "kind": "branch", "pincode": "012345"}, 422),
        ({"name": "head OFFICE", "kind": "branch"}, 409),
    ):
        refused = await client.post(url, headers=owner.headers, json=body)
        assert refused.status_code == code, (body, refused.text)

    store = await client.post(
        url,
        headers=owner.headers,
        json={
            "name": "Bengaluru warehouse",
            "kind": "warehouse",
            "stateCode": "29",
            "gstin": KARNATAKA,
            "pincode": "560001",
            "primary": True,
        },
    )
    assert store.status_code == 201, store.text
    listed = (await client.get(url, headers=agent)).json()
    # One primary: the new one took over, and members can read the list.
    assert [(item["name"], item["primary"]) for item in listed] == [
        ("Bengaluru warehouse", True),
        ("Head office", False),
    ]
    assert (
        await client.post(url, headers=agent, json={"name": "Mine", "kind": "office"})
    ).status_code == 403

    changed = await client.patch(
        f"{url}/1", headers=owner.headers, json={"name": "Mumbai office", "kind": "branch"}
    )
    assert changed.status_code == 200 and changed.json()["gstin"] is None
    assert (await client.get(url, headers=other.headers)).json() == []
    assert (await client.delete(f"{url}/1", headers=other.headers)).status_code == 404
    assert (await client.delete(f"{url}/1", headers=owner.headers)).status_code == 204
    again = await client.post(url, headers=owner.headers, json={"name": "Pune", "kind": "branch"})
    # Numbers are never reused, so stock kept against an old one is not moved to the new one.
    assert again.json()["id"] == 3

    audit = (await client.get("/v1/audit/events?area=settings", headers=owner.headers)).json()[
        "events"
    ]
    words = {event["what"] for event in audit}
    assert {
        "Added a company location",
        "Changed a company location",
        "Removed a company location",
    } <= words

    async with session_factory()() as db:
        await set_context(db, tenant_id=other.tenant_id, user_id=other.user_id)
        assert not (await db.execute(text("SELECT id FROM company_locations"))).all()
        await set_context(db, tenant_id=owner.tenant_id, user_id=owner.user_id)
        query = text("SELECT ref, removed_at IS NULL FROM company_locations")
        rows = (await db.execute(query)).all()
        assert sorted(tuple(row) for row in rows) == [(1, False), (2, True), (3, True)]


async def test_date_and_number_style_are_saved_and_reach_the_session(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    agent = await accept_new(client, await invite(client, mailbox, owner, "g@example.com"))

    # A new company writes dates and numbers the Indian way, in rupees.
    fresh = (await client.get("/v1/organization/profile", headers=owner.headers)).json()
    assert (fresh["dateFormat"], fresh["defaultLanguage"], fresh["currency"]) == (
        "DD/MM/YYYY",
        "en-IN",
        "INR",
    )
    me = (await client.get("/v1/me", headers=owner.headers)).json()["tenant"]
    assert (me["dateFormat"], me["locale"], me["currency"], me["timezone"]) == (
        "DD/MM/YYYY",
        "en-IN",
        "INR",
        "Asia/Kolkata",
    )

    saved = await client.patch(
        "/v1/organization/profile",
        headers=owner.headers,
        json={"dateFormat": "YYYY-MM-DD", "defaultLanguage": "en-GB", "timezone": "Asia/Dubai"},
    )
    assert saved.status_code == 200, saved.text
    assert (saved.json()["dateFormat"], saved.json()["defaultLanguage"]) == ("YYYY-MM-DD", "en-GB")
    # Everyone in the company reads the same settings from their session.
    theirs = (await client.get("/v1/me", headers=agent)).json()["tenant"]
    assert (theirs["dateFormat"], theirs["locale"], theirs["timezone"]) == (
        "YYYY-MM-DD",
        "en-GB",
        "Asia/Dubai",
    )

    # Only what the app can honour is accepted: no other date patterns, languages or currencies.
    for body in ({"dateFormat": "D MMM YY"}, {"defaultLanguage": "hi-IN"}, {"currency": "USD"}):
        refused = await client.patch("/v1/organization/profile", headers=owner.headers, json=body)
        assert refused.status_code == 422, (body, refused.text)
    # And someone who does not manage settings cannot change them.
    refused = await client.patch(
        "/v1/organization/profile", headers=agent, json={"dateFormat": "MM/DD/YYYY"}
    )
    assert refused.status_code == 403


async def test_a_registration_change_is_audited_with_what_it_was_and_became(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    punjab = {"registeredAddress": "4 Mall Road, Ludhiana", "city": "Ludhiana", "state": "Punjab"}
    gujarat = {
        "registeredAddress": "9 Ring Road, Surat",
        "city": "Surat",
        "state": "Gujarat",
        "entityType": "llp",
        "pan": "AAPFU0939F",
        "website": "https://example.com",
    }
    for registration in (punjab, gujarat, gujarat, punjab):
        saved = await client.patch(
            "/v1/organization/profile",
            headers=owner.headers,
            json={"industry": "Textiles", "registration": registration},
        )
        assert saved.status_code == 200, saved.text

    events = (await client.get("/v1/audit/events?area=settings", headers=owner.headers)).json()
    said = [
        {d["label"]: d["value"] for d in event["details"]}
        for event in events["events"]
        if event["what"] == "Updated the company profile"
    ]
    # Newest first; saving the same registration again wrote nothing.
    assert len(said) == 3
    back, there, first = said
    assert first["State"] == "none → Punjab" and "industry" in first["What changed"]
    assert there["State"] == "Punjab → Gujarat"
    assert there["City"] == "Ludhiana → Surat"
    assert there["Registered address"] == "4 Mall Road, Ludhiana → 9 Ring Road, Surat"
    assert there["Entity type"] == "none → LLP"
    # A registration number is said to be there, never written out in full.
    assert there["PAN"] == "none → ending 939F"
    assert there["Website"] == "changed"
    assert "AAPFU0939F" not in str(said)
    assert back["State"] == "Gujarat → Punjab" and back["PAN"] == "ending 939F → none"
    assert back["What changed"] == ("city, entity type, pan, registered address, state, website")


async def test_a_website_must_be_an_address(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    url = "/v1/organization/profile"
    for website in ("not a website %%%", "example"):
        refused = await client.patch(
            url, headers=owner.headers, json={"registration": {"website": website}}
        )
        assert refused.status_code == 422
        assert "website's address" in refused.json()["error"]["message"]
    for website in ("example.in", "https://www.example.in/about", None):
        saved = await client.patch(
            url, headers=owner.headers, json={"registration": {"website": website}}
        )
        assert saved.status_code == 200, saved.text
