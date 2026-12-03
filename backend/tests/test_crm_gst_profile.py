"""One GST profile per customer company: a real GSTIN (check character and state code), a place
of supply from the state list, and the company as the only home of its people's billing
details."""

import httpx
import pytest
from pydantic import ValidationError

from janus_api.core import gst
from janus_api.core.errors import ApiError
from janus_api.crm.accounts import check_billing
from janus_api.crm.schemas import AccountIn, ContactUpdate
from tests.conftest import Mailbox
from tests.helpers import signup

MAHARASHTRA = "27AAPFU0939F1ZV"
KARNATAKA = "29AAPFU0939F1ZR"


@pytest.mark.parametrize(
    "gstin", [MAHARASHTRA, KARNATAKA, "27ABCDE1234F1Z0", "07AAACJ1234K1ZS", "06AABCA1234F1ZD"]
)
def test_a_real_gstin_passes(gstin: str) -> None:
    assert gst.gstin_problem(gstin) is None
    assert AccountIn(gstin=gstin.lower()).gstin == gstin


def test_a_wrong_last_character_is_named() -> None:
    problem = gst.gstin_problem("27ABCDE1234F1Z5")
    assert problem == (
        "GSTIN 27ABCDE1234F1Z5 has a wrong last character — check it against the GST certificate."
    )
    with pytest.raises(ApiError) as refused:
        check_billing(AccountIn(gstin="27abcde1234f1z5"))
    assert refused.value.code == "invalid_gstin" and "27ABCDE1234F1Z5" in refused.value.message


@pytest.mark.parametrize("prefix", ["00", "28", "40", "96", "99"])
def test_the_first_two_digits_must_be_a_state(prefix: str) -> None:
    body = "AAPFU0939F1Z"
    gstin = prefix + body + gst.gstin_check_character(prefix + body)
    assert "not an Indian state code" in (gst.gstin_problem(gstin) or "")


def test_shape_is_checked_before_the_checksum() -> None:
    assert "not in the right format" in (gst.gstin_problem("123") or "")
    with pytest.raises(ApiError) as refused:
        check_billing(ContactUpdate(gstin="27AAPFU0939F1Z"))
    assert "not in the right format" in refused.value.message


def test_place_of_supply_comes_from_the_state_list() -> None:
    assert AccountIn(placeOfSupply="maharashtra").placeOfSupply == "Maharashtra"
    assert AccountIn(placeOfSupply="29").placeOfSupply == "Karnataka"
    assert AccountIn(placeOfSupply="Orissa").placeOfSupply == "Odisha"
    assert AccountIn(placeOfSupply=None).placeOfSupply is None
    for data in (AccountIn(placeOfSupply="Mumbai"), ContactUpdate(placeOfSupply="Mumbai")):
        with pytest.raises(ApiError) as refused:
            check_billing(data)
        assert refused.value.code == "invalid_place_of_supply"
    check_billing(AccountIn(placeOfSupply="", gstin=""))  # clearing both is fine


def test_credit_limit_is_never_negative() -> None:
    with pytest.raises(ValidationError):
        AccountIn(creditLimit=-1)
    with pytest.raises(ValidationError):
        ContactUpdate(creditLimit=-1)


async def _lead(
    client: httpx.AsyncClient, headers: dict[str, str], key: str, phone: str, company: str
) -> dict:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": key},
        json={"name": f"Buyer {key}", "phone": phone, "company": company},
    )
    assert made.status_code == 201, made.text
    return made.json()


async def test_people_in_a_company_share_its_one_gst_profile(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    first = await _lead(client, owner.headers, "g-1", "9000002001", "Gupta Steel")
    second = await _lead(client, owner.headers, "g-2", "9000002002", "Gupta Steel")

    # Saved from one person's page, it lands on the company...
    saved = await client.patch(
        f"/v1/contacts/{first['customerId']}",
        headers=owner.headers,
        json={"gstin": MAHARASHTRA, "placeOfSupply": "maharashtra", "creditLimit": 500000},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["billingOn"] == "company"
    assert saved.json()["placeOfSupply"] == "Maharashtra"
    account_id = saved.json()["accountId"]
    company = (await client.get(f"/v1/accounts/{account_id}", headers=owner.headers)).json()
    assert company["gstin"] == MAHARASHTRA and company["creditLimit"] == 500000

    # ...and every person there sees the same, with no copy of their own.
    other = (await client.get(f"/v1/contacts/{second['customerId']}", headers=owner.headers)).json()
    assert other["gstin"] == MAHARASHTRA and other["placeOfSupply"] == "Maharashtra"
    assert other["billingOn"] == "company"

    # Changed on the company, it changes for its people.
    await client.patch(
        f"/v1/accounts/{account_id}", headers=owner.headers, json={"gstin": KARNATAKA}
    )
    again = (await client.get(f"/v1/contacts/{first['customerId']}", headers=owner.headers)).json()
    assert again["gstin"] == KARNATAKA

    # A wrong GSTIN or a made-up state is refused with words a person can act on.
    wrong = await client.patch(
        f"/v1/contacts/{first['customerId']}",
        headers=owner.headers,
        json={"gstin": "27ABCDE1234F1Z5"},
    )
    assert wrong.status_code == 422
    assert wrong.json()["error"]["message"] == (
        "GSTIN 27ABCDE1234F1Z5 has a wrong last character — check it against the GST certificate."
    )
    state = await client.patch(
        f"/v1/accounts/{account_id}", headers=owner.headers, json={"placeOfSupply": "Bombay"}
    )
    assert state.status_code == 422
    assert state.json()["error"]["code"] == "invalid_place_of_supply"


async def test_an_individual_needs_a_company_for_a_gstin_and_brings_details_when_joining(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    person = await _lead(client, owner.headers, "i-1", "9000002101", "")
    url = f"/v1/contacts/{person['customerId']}"

    refused = await client.patch(url, headers=owner.headers, json={"gstin": MAHARASHTRA})
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "gstin_needs_company"

    # An individual customer keeps their own place of supply and terms.
    own = await client.patch(
        url, headers=owner.headers, json={"placeOfSupply": "Goa", "paymentTerms": "15 days"}
    )
    assert own.status_code == 200, own.text
    assert own.json()["billingOn"] == "person" and own.json()["placeOfSupply"] == "Goa"

    # Given a company (and a GSTIN in the same save), the details move to the company.
    joined = await client.patch(
        url, headers=owner.headers, json={"company": "Kamat Foods", "gstin": "30AAPFU0939F1ZW"}
    )
    assert joined.status_code == 422  # 30 + this PAN has a different check character
    good = "30AAPFU0939F1Z" + gst.gstin_check_character("30AAPFU0939F1Z")
    joined = await client.patch(
        url, headers=owner.headers, json={"company": "Kamat Foods", "gstin": good}
    )
    assert joined.status_code == 200, joined.text
    body = joined.json()
    assert body["billingOn"] == "company"
    assert (body["gstin"], body["placeOfSupply"], body["paymentTerms"]) == (
        good,
        "Goa",
        "15 days",
    )
    company = (await client.get(f"/v1/accounts/{body['accountId']}", headers=owner.headers)).json()
    assert company["placeOfSupply"] == "Goa" and company["gstin"] == good

    # Leaving the company leaves its GST profile behind.
    out = await client.put(f"{url}/company", headers=owner.headers, json={"accountId": None})
    assert out.status_code == 204
    alone = (await client.get(url, headers=owner.headers)).json()
    assert alone["billingOn"] == "person"
    assert alone["gstin"] is None and alone["placeOfSupply"] is None
