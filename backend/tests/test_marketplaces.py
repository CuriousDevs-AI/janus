"""Marketplaces: IndiaMART push + pull, JustDial push, TradeIndia pull, email-forward portals."""

import json
import os
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.core.redact import redact
from janus_api.plugins.marketplaces import poller
from janus_api.worker.service import run_once
from tests.conftest import Mailbox
from tests.helpers import Account, signup

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class Provider:
    """A fake provider API: answers queued responses and records every request."""

    def __init__(self) -> None:
        self.answers: list[Callable[[httpx.Request], httpx.Response]] = []
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.answers:
            raise AssertionError(f"Unexpected call to {request.url.host}")
        return self.answers.pop(0)(request)

    def json(self, body: object, status: int = 200) -> None:
        self.answers.append(lambda _: httpx.Response(status, json=body))

    def raw(self, body: str, status: int = 200, kind: str = "text/html") -> None:
        self.answers.append(
            lambda _: httpx.Response(status, text=body, headers={"content-type": kind})
        )


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Provider:
    fake = Provider()
    monkeypatch.setattr(poller, "TRANSPORT", httpx.MockTransport(fake.handler))
    return fake


async def drain(worker: async_sessionmaker[AsyncSession]) -> None:
    while await run_once(worker):
        pass


async def connect(
    client: httpx.AsyncClient, owner: Account, plugin: str, **extra: Any
) -> dict[str, Any]:
    made = await client.post(
        "/v1/plugins/marketplaces/connections",
        headers=owner.headers,
        json={"plugin": plugin, "label": f"{plugin} test", **extra},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def leads(client: httpx.AsyncClient, owner: Account) -> list[dict[str, Any]]:
    response = await client.get("/v1/leads", headers=owner.headers)
    assert response.status_code == 200, response.text
    return list(response.json())


async def account(client: httpx.AsyncClient, owner: Account, connection_id: str) -> dict[str, Any]:
    response = await client.get(f"/v1/plugins/connections/{connection_id}", headers=owner.headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def details(client: httpx.AsyncClient, owner: Account, connection_id: str) -> dict[str, Any]:
    response = await client.get(f"/v1/plugins/marketplaces/{connection_id}", headers=owner.headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def make_due(admin_engine: AsyncEngine, connection_id: str, **columns: object) -> None:
    sets = ", ".join(["due_at = now()"] + [f"{k} = :{k}" for k in columns])
    async with admin_engine.begin() as db:
        await db.execute(
            text(f"UPDATE marketplace_state SET {sets} WHERE connection_id = :id"),
            {"id": int(connection_id), **columns},
        )


def ist(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")


def indiamart_lead(query_id: str, **overrides: str) -> dict[str, str]:
    """The sample lead from IndiaMART's Push API page, field for field."""
    lead = {
        "UNIQUE_QUERY_ID": query_id,
        "QUERY_TYPE": "B",
        "QUERY_TIME": "2024-04-10 11:17:14",
        "SENDER_NAME": "Prabhat",
        "SENDER_MOBILE": "+91-9999999999",
        "SENDER_EMAIL": "abcdeprabhat@gmail.com",
        "SUBJECT": "Requirement for Empty Mineral Water Bottle",
        "SENDER_COMPANY": "ABC Pvt Ltd.",
        "SENDER_ADDRESS": "Sec 135, Noida, Uttar Pradesh",
        "SENDER_CITY": "Noida",
        "SENDER_STATE": "Uttar Pradesh",
        "SENDER_PINCODE": "201304",
        "SENDER_COUNTRY_ISO": "IN",
        "SENDER_MOBILE_ALT": "+91-8888888888",
        "SENDER_PHONE": "0120-22222222",
        "SENDER_PHONE_ALT": "0120-11111111",
        "SENDER_EMAIL_ALT": "prabhatabcde@gmail.com",
        "QUERY_PRODUCT_NAME": "Mineral Water Bottle",
        "QUERY_MESSAGE": "I want to buy Empty Mineral Water Bottle.\\nQuantity: 5000 Piece",
        "QUERY_MCAT_NAME": "Mineral Water Bottle",
        "CALL_DURATION": "",
        "RECEIVER_MOBILE": "",
    }
    lead.update(overrides)
    return lead


def path(url: str) -> str:
    return httpx.URL(url).path


# ── Catalogue ────────────────────────────────────────────────────────────────────────────────


async def test_marketplaces_are_available_with_their_own_setup(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    catalog = (await client.get("/v1/plugins/catalog", headers=owner.headers)).json()
    by_key = {p["key"]: p for c in catalog for p in c["plugins"]}
    for key in (
        "indiamart",
        "justdial",
        "tradeindia",
        "exportersindia",
        "sulekha",
        "99acres",
        "magicbricks",
        "housing",
        "shiksha",
        "collegedekho",
        "email_portal",
    ):
        assert by_key[key]["availability"] == "available", key
        assert by_key[key]["steps"], key
    assert "Beta: confirm with TradeIndia" in by_key["tradeindia"]["note"]
    assert "JustDial" in by_key["justdial"]["note"] and "staff" in by_key["justdial"]["note"]
    assert [f["key"] for f in by_key["tradeindia"]["fields"]] == [
        "label",
        "user_id",
        "profile_id",
        "key",
    ]
    # The generic connect does not make a half-set-up marketplace account.
    refused = await client.post(
        "/v1/plugins/connections",
        headers=owner.headers,
        json={"plugin": "indiamart", "label": "Delhi"},
    )
    assert refused.json()["error"]["code"] == "use_marketplace_setup"


# ── IndiaMART push ───────────────────────────────────────────────────────────────────────────


async def test_indiamart_push_makes_one_lead_per_enquiry(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    made = await connect(client, owner, "indiamart")
    url = made["callbackUrl"]
    assert "/v1/ingest/marketplaces/" in url and made["marketplace"]["intakeUrl"] == url
    assert made["health"] == "needs_attention"
    assert "Waiting for IndiaMART's first pushed lead" in made["healthReason"]
    # IndiaMART checks the URL answers.
    assert (await client.get(path(url))).status_code == 200
    body = {"CODE": 200, "STATUS": "SUCCESS", "RESPONSE": indiamart_lead("621654886")}
    pushed = await client.post(path(url), json=body)
    assert pushed.status_code == 200 and pushed.json()["CODE"] == 200
    # A retry of the same lead (IndiaMART retries until it sees 200) is still 200, never a 2nd lead.
    again = await client.post(path(url), json=body)
    assert again.status_code == 200 and again.json()["received"] == 0
    await drain(worker)
    rows = await leads(client, owner)
    assert len(rows) == 1
    lead = rows[0]
    assert lead["phone"] == "+919999999999" and lead["email"] == "abcdeprabhat@gmail.com"
    assert lead["contactName"] == "Prabhat" and lead["company"] == "ABC Pvt Ltd."
    assert lead["source"] == "indiamart"
    assert lead["campaign"] == "Buy lead · Mineral Water Bottle"
    for words in (
        "Product: Mineral Water Bottle",
        "Location: Noida, Uttar Pradesh 201304",
        "Other phone: +918888888888",
        "Other email: prabhatabcde@gmail.com",
        "Quantity: 5000 Piece",
        "IndiaMART enquiry 621654886 (Buy lead) on 10 Apr 2024 11:17.",
    ):
        assert words in lead["requirement"], words
    shown = await account(client, owner, made["id"])
    assert shown["health"] == "connected", shown["healthReason"]
    assert (await details(client, owner, made["id"]))["pushed"] == 1
    # A wrapped body (IndiaMART's sender envelope) and a phone call (PNS) are read too.
    call = indiamart_lead(
        "777",
        QUERY_TYPE="P",
        SENDER_MOBILE="+91-9876543210",
        SENDER_EMAIL="",
        SENDER_EMAIL_ALT="",
        SENDER_MOBILE_ALT="",
        CALL_DURATION="45",
        RECEIVER_MOBILE="+91-9000000000",
    )
    wrapped = await client.post(path(url), json={"body": {"CODE": 200, "RESPONSE": call}})
    assert wrapped.json()["received"] == 1
    await drain(worker)
    by_phone = {r["phone"]: r for r in await leads(client, owner)}
    assert "Call length: 45 seconds" in by_phone["+919876543210"]["requirement"]
    assert "Your number called: +91-9000000000" in by_phone["+919876543210"]["requirement"]
    # Without the token, or with a wrong one, nothing is stored.
    wrong = url.rsplit("/", 1)[0] + "/" + "x" * 43
    assert (await client.post(path(wrong), json=body)).status_code == 401
    # Not JSON: still 200 (a refusal only makes IndiaMART retry and then switch push off).
    junk = await client.post(path(url), content=b"not json", headers={"content-type": "text/plain"})
    assert junk.status_code == 200
    assert "could not read" in (await account(client, owner, made["id"]))["lastError"]


async def test_indiamart_url_stops_after_disconnect_and_rotates(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    made = await connect(client, owner, "indiamart")
    body = {"CODE": 200, "RESPONSE": indiamart_lead("1")}
    rotated = await client.post(
        f"/v1/plugins/connections/{made['id']}/rotate-secret", headers=owner.headers
    )
    assert rotated.status_code == 200, rotated.text
    new_url = rotated.json()["callbackUrl"]
    assert new_url != made["callbackUrl"] and "/v1/ingest/marketplaces/" in new_url
    assert (await client.post(path(made["callbackUrl"]), json=body)).status_code == 401
    assert (await client.post(path(new_url), json=body)).status_code == 200
    await client.post(f"/v1/plugins/connections/{made['id']}/disconnect", headers=owner.headers)
    assert (await client.post(path(new_url), json=body)).status_code == 404


# ── IndiaMART pull ───────────────────────────────────────────────────────────────────────────

KEY = "gIhfk7cDWoxdqBeFv+sb7kevHW7O1Axy"


async def test_indiamart_pull_backfills_dedupes_and_keeps_the_gap(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    provider: Provider,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    made = await connect(client, owner, "indiamart", credentials={"crmKey": KEY}, backfillDays=30)
    info = made["marketplace"]
    assert info["pollEnabled"] and info["keyHint"] == "…1Axy"
    assert made["health"] == "connected", made["healthReason"]
    provider.json(
        {
            "CODE": 200,
            "STATUS": "SUCCESS",
            "MESSAGE": "",
            "TOTAL_RECORDS": 2,
            "RESPONSE": [
                {**indiamart_lead("100"), "SUBJECT": None, "SENDER_PHONE": None},
                {
                    **indiamart_lead("101"),
                    "SENDER_MOBILE": "+91-9811111111",
                    "SENDER_EMAIL": None,
                    "SENDER_EMAIL_ALT": None,
                    "SENDER_MOBILE_ALT": None,
                    "QUERY_TYPE": "W",
                },
            ],
        }
    )
    assert await poller.poll_once(worker)
    request = provider.requests[0]
    assert request.url.host == "mapi.indiamart.com"
    assert request.url.path == "/wservce/crm/crmListing/v2/"
    assert request.url.params["glusr_crm_key"] == KEY
    start = datetime.strptime(request.url.params["start_time"], "%d-%b-%Y%H:%M:%S")
    end = datetime.strptime(request.url.params["end_time"], "%d-%b-%Y%H:%M:%S")
    assert timedelta(days=6) < end - start <= timedelta(days=7)  # One 7-day window per call.
    await drain(worker)
    assert len(await leads(client, owner)) == 2
    state = await details(client, owner, made["id"])
    assert state["pulled"] == 2 and state["lastOkAt"] and 0 < state["backfillPercent"] < 100
    # The next call waits at least five minutes, even when asked to fetch now.
    asked = await client.post(
        f"/v1/plugins/marketplaces/{made['id']}/fetch", headers=owner.headers, json={}
    )
    next_at = datetime.fromisoformat(asked.json()["nextAt"])
    assert next_at - datetime.fromisoformat(state["lastCallAt"]) >= timedelta(minutes=5)
    await make_due(admin_engine, made["id"])
    assert await poller.poll_once(worker)  # Claimed, but too soon: no call.
    assert len(provider.requests) == 1
    # The same lead pushed later is not a second lead.
    url = (
        await client.post(
            f"/v1/plugins/connections/{made['id']}/rotate-secret", headers=owner.headers
        )
    ).json()["callbackUrl"]
    assert (await client.post(path(url), json={"RESPONSE": indiamart_lead("100")})).json()[
        "received"
    ] == 0
    # Push has worked; then the pull finds a fresh lead the push never sent: say so.
    assert (await client.post(path(url), json={"RESPONSE": indiamart_lead("200")})).json()[
        "received"
    ] == 1
    recent = ist(datetime.now(IST) - timedelta(minutes=30))
    provider.json(
        {
            "CODE": 200,
            "RESPONSE": [
                indiamart_lead(
                    "300",
                    QUERY_TIME=recent,
                    SENDER_MOBILE="+91-9822222222",
                    SENDER_EMAIL="x300@example.com",
                )
            ],
        }
    )
    await make_due(admin_engine, made["id"], last_call_at=datetime.now(IST) - timedelta(minutes=6))
    assert await poller.poll_once(worker)
    shown = await account(client, owner, made["id"])
    assert shown["health"] == "needs_attention"
    assert "only through the pull key" in shown["healthReason"]
    assert "48 hours" in shown["healthReason"]
    # When the push delivers again, the warning clears.
    await client.post(path(url), json={"RESPONSE": indiamart_lead("400")})
    assert "only through" not in (await account(client, owner, made["id"]))["healthReason"]


async def test_indiamart_rate_limit_block_and_expired_key(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    provider: Provider,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    made = await connect(client, owner, "indiamart", credentials={"crmKey": KEY})
    # More than 5 calls a minute: IndiaMART blocks the key for 15 minutes.
    provider.json(
        {
            "CODE": 429,
            "STATUS": "FAILURE",
            "MESSAGE": "Too Many  Requests",
            "APP_AUTH_FAILURE_CODE": 429,
            "unique_id": "",
        },
        status=429,
    )
    assert await poller.poll_once(worker)
    state = await details(client, owner, made["id"])
    blocked = datetime.fromisoformat(state["blockedUntil"])
    assert blocked - datetime.fromisoformat(state["lastCallAt"]) >= timedelta(minutes=15)
    assert datetime.fromisoformat(state["nextAt"]) >= blocked
    # Nothing is called while blocked, however often the worker runs.
    await make_due(admin_engine, made["id"])
    assert await poller.poll_once(worker)
    assert len(provider.requests) == 1
    # The key expired from 7 days without use.
    provider.json(
        {
            "CODE": 401,
            "STATUS": "FAILURE",
            "MESSAGE": "Pull API Key that you are using has expired as it was no longer in use. "
            "Kindly generate the new Pull API Key",
            "TOTAL_RECORDS": 0,
            "RESPONSE": [],
        }
    )
    await make_due(
        admin_engine,
        made["id"],
        blocked_until=None,
        last_call_at=datetime.now(IST) - timedelta(minutes=6),
    )
    assert await poller.poll_once(worker)
    shown = await account(client, owner, made["id"])
    assert shown["health"] == "needs_attention"
    assert "expired the pull key" in shown["healthReason"]
    assert "expired the pull key" in shown["lastError"]
    # Pasting the new key clears it and asks for a fetch as soon as the gap allows.
    fixed = await client.put(
        f"/v1/plugins/marketplaces/{made['id']}/credentials",
        headers=owner.headers,
        json={"credentials": {"crmKey": "NewKey1234567890abcdefgh"}},
    )
    assert fixed.status_code == 200, fixed.text
    assert fixed.json()["problem"] is None and fixed.json()["keyHint"] == "…efgh"
    assert (await account(client, owner, made["id"]))["lastError"] is None
    # No leads in the window (CODE 204) is a success, not an error.
    provider.json(
        {
            "CODE": 204,
            "STATUS": "FAILURE",
            "MESSAGE": "There are no leads in the given "
            "time duration. Please try for a different duration.",
            "RESPONSE": [],
        }
    )
    await make_due(admin_engine, made["id"], last_call_at=datetime.now(IST) - timedelta(minutes=6))
    assert await poller.poll_once(worker)
    assert provider.requests[-1].url.params["glusr_crm_key"] == "NewKey1234567890abcdefgh"
    after = await details(client, owner, made["id"])
    assert after["problem"] is None and after["lastOkAt"]
    # A key left unused for days: warn before IndiaMART expires it.
    await make_due(
        admin_engine,
        made["id"],
        last_ok_at=datetime.now(IST) - timedelta(days=4),
    )
    reason = (await account(client, owner, made["id"]))["healthReason"]
    assert "expires a key unused for 7 days" in reason
    # Their side down: backed off, and said after three failures.
    for _ in range(3):
        provider.json({"CODE": 500, "STATUS": "FAILURE", "MESSAGE": "Some Error Occured"})
        await make_due(
            admin_engine, made["id"], last_call_at=datetime.now(IST) - timedelta(minutes=6)
        )
        assert await poller.poll_once(worker)
    broken = await details(client, owner, made["id"])
    assert "Some Error Occured" in broken["problem"]
    assert datetime.fromisoformat(broken["nextAt"]) - datetime.fromisoformat(
        broken["lastCallAt"]
    ) >= timedelta(minutes=19)


async def test_bad_indiamart_key_is_refused(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    refused = await client.post(
        "/v1/plugins/marketplaces/connections",
        headers=owner.headers,
        json={"plugin": "indiamart", "credentials": {"crmKey": "short"}},
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "invalid_key"


# ── JustDial ─────────────────────────────────────────────────────────────────────────────────


async def test_justdial_guided_email_and_tolerant_receiver(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    made = await connect(client, owner, "justdial")
    url = made["callbackUrl"]
    email = made["marketplace"]["guidedEmail"]
    assert url in email["body"] and "JustDial" in email["subject"]
    assert "Waiting for JustDial's first lead" in made["healthReason"]
    # GET with a query string (how LeadSquared says JustDial is configured).
    got = await client.get(
        path(url),
        params={
            "leadid": "JD123",
            "leadtype": "category",
            "prefix": "Mr",
            "name": "Ravi Kumar",
            "mobile": "9876501234",
            "email": "ravi@example.com",
            "date": "2026-11-29",
            "time": "10:15:00",
            "category": "Interior Designers",
            "city": "Pune",
            "area": "Baner",
            "pincode": "411045",
            "dncmobile": "0",
        },
    )
    assert got.status_code == 200 and got.text == "RECEIVED"
    # The same lead again (JustDial retries): RECEIVED, no second lead.
    assert (
        await client.get(path(url), params={"leadid": "JD123", "mobile": "9876501234"})
    ).text == "RECEIVED"
    # POST as a form.
    form = await client.post(
        path(url),
        data={"leadid": "JD124", "name": "Asha", "mobile": "09812345678", "city": "Delhi"},
    )
    assert form.text == "RECEIVED"
    # POST JSON, no lead id: deduped on the phone and time.
    sample = {"name": "Neha", "phone": "+91 98123 00000", "date": "29-11-2026", "time": "11:00"}
    for _ in range(2):
        assert (await client.post(path(url), json=sample)).text == "RECEIVED"
    await drain(worker)
    rows = {r["phone"]: r for r in await leads(client, owner)}
    assert set(rows) == {"+919876501234", "+919812345678", "+919812300000"}
    ravi = rows["+919876501234"]
    assert ravi["contactName"] == "Mr Ravi Kumar" and ravi["source"] == "webhook"
    assert "Category: Interior Designers" in ravi["requirement"]
    assert "Area: Baner" in ravi["requirement"] and "Pune" in ravi["requirement"]
    assert "JustDial enquiry JD123" in ravi["requirement"]
    assert (await account(client, owner, made["id"]))["health"] == "connected"


# ── TradeIndia ───────────────────────────────────────────────────────────────────────────────


async def test_tradeindia_pulls_one_day_at_a_time(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],
    provider: Provider,
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    missing = await client.post(
        "/v1/plugins/marketplaces/connections",
        headers=owner.headers,
        json={"plugin": "tradeindia", "credentials": {"userId": "123"}},
    )
    assert missing.json()["error"]["code"] == "missing_credentials"
    creds = {"userId": "1234567", "profileId": "7654321", "key": "abcDEF123456"}
    made = await connect(client, owner, "tradeindia", credentials=creds, backfillDays=2)
    assert made["callbackUrl"] is None  # TradeIndia does not push.
    provider.json(
        [
            {
                "rfi_id": "98765",
                "sender_name": "Sunil Traders",
                "sender_mobile": "+919811122233",
                "sender_email": "sunil@example.com",
                "sender_co": "Sunil Traders",
                "sender_city": "Ludhiana",
                "sender_state": "Punjab",
                "sender_country": "India",
                "subject": "Requirement of GI pipes",
                "message": "<p>Need 200 &amp; more</p>",
                "product_name": "GI Pipe",
                "quantity": "200 pieces",
                "generated_date": "2026-11-28",
                "generated_time": "14:20:00",
            }
        ]
    )
    assert await poller.poll_once(worker)
    params = provider.requests[0].url.params
    assert provider.requests[0].url.host == "www.tradeindia.com"
    assert provider.requests[0].url.path == "/utils/my_inquiry.html"
    assert params["userid"] == "1234567" and params["profile_id"] == "7654321"
    assert params["key"] == "abcDEF123456" and params["from_date"] == params["to_date"]
    assert params["page_no"] == "1"
    await drain(worker)
    lead = (await leads(client, owner))[0]
    assert lead["phone"] == "+919811122233" and lead["company"] == "Sunil Traders"
    assert (
        "Need 200 & more" in lead["requirement"] and "Quantity: 200 pieces" in lead["requirement"]
    )
    state = await details(client, owner, made["id"])
    # Next: the following day, after a polite gap.
    assert datetime.fromisoformat(state["nextAt"]) - datetime.fromisoformat(
        state["lastCallAt"]
    ) >= timedelta(seconds=60)
    # The same inquiry fetched again is not a second lead.
    provider.json([{"rfi_id": "98765", "sender_mobile": "+919811122233"}])
    await make_due(admin_engine, made["id"], last_call_at=datetime.now(IST) - timedelta(minutes=2))
    assert await poller.poll_once(worker)
    await drain(worker)
    assert len(await leads(client, owner)) == 1
    # Rate limited: back off for 15 minutes.
    provider.raw("Rate limit exceed", status=403, kind="text/plain")
    await make_due(admin_engine, made["id"], last_call_at=datetime.now(IST) - timedelta(minutes=2))
    assert await poller.poll_once(worker)
    state = await details(client, owner, made["id"])
    assert datetime.fromisoformat(state["blockedUntil"]) - datetime.fromisoformat(
        state["lastCallAt"]
    ) >= timedelta(minutes=15)
    # Wrong values: TradeIndia answers a web page.
    provider.raw("<html><body>Login</body></html>")
    await make_due(
        admin_engine,
        made["id"],
        blocked_until=None,
        last_call_at=datetime.now(IST) - timedelta(minutes=2),
    )
    assert await poller.poll_once(worker)
    shown = await account(client, owner, made["id"])
    assert shown["health"] == "needs_attention" and "My Inquiry API" in shown["healthReason"]


# ── Email-forward portals ────────────────────────────────────────────────────────────────────


def mime(sender: str, subject: str, body: str, message_id: str, html: bool = False) -> bytes:
    kind = "text/html" if html else "text/plain"
    return (
        f"From: {sender}\r\nTo: leads@business.example\r\nSubject: {subject}\r\n"
        f"Message-ID: <{message_id}>\r\nDate: Sat, 29 Nov 2026 10:00:00 +0530\r\n"
        f"MIME-Version: 1.0\r\nContent-Type: {kind}; charset=utf-8\r\n\r\n{body}"
    ).encode()


async def test_portal_emails_become_leads(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    acres = await connect(client, owner, "99acres")
    assert acres["marketplace"]["email"] and acres["marketplace"]["push"]
    assert "Waiting for the first 99acres lead" in acres["healthReason"]
    url = path(acres["callbackUrl"])
    # A forwarded 99acres response, as raw MIME (Cloudflare Email Routing).
    forwarded = (
        "---------- Forwarded message ---------\n"
        "From: 99acres <noreply@99acres.com>\n\n"
        "A buyer has responded to your property.\n"
        "Name: Karan Mehta\nEmail: karan.mehta@example.com\nMobile: +91-9988776655\n"
        "Property ID: A12345\nLocality: Wakad\nCity: Pune\nBudget: 85 Lac\n"
    )
    sent = await client.post(
        url,
        content=mime(
            "me@business.example",
            "Fwd: Response on your property in Wakad, Pune",
            forwarded,
            "m1@x",
        ),
        headers={"content-type": "message/rfc822"},
    )
    assert sent.status_code == 200, sent.text
    # The same mail forwarded twice is one lead.
    await client.post(
        url,
        content=mime("me@business.example", "Fwd: Response", forwarded, "m1@x"),
        headers={"content-type": "message/rfc822"},
    )
    # Shiksha as Postmark JSON, with an HTML table.
    shiksha = await connect(client, owner, "shiksha")
    table = (
        "<table><tr><td>Student Name</td><td>Priya Singh</td></tr>"
        "<tr><td>Mobile</td><td>9123456780</td></tr>"
        "<tr><td>Email</td><td>priya@example.com</td></tr>"
        "<tr><td>Course Interested</td><td>MBA</td></tr>"
        "<tr><td>City</td><td>Lucknow</td></tr></table>"
    )
    postmark = {
        "From": "Shiksha <leads@shiksha.com>",
        "FromFull": {"Email": "leads@shiksha.com"},
        "Subject": "New enquiry for MBA",
        "MessageID": "pm-1",
        "TextBody": "",
        "HtmlBody": table,
        "Headers": [{"Name": "Message-ID", "Value": "<pm-1@shiksha>"}],
    }
    assert (await client.post(path(shiksha["callbackUrl"]), json=postmark)).status_code == 200
    # An unknown layout with a phone number in it: a lead, flagged "Check mapping".
    other = await connect(client, owner, "email_portal")
    odd = "Someone wants a quote.\nCall them on 98450 12345 about the 3BHK flat.\nThanks"
    await client.post(
        path(other["callbackUrl"]),
        content=mime("alerts@someportal.in", "You have a new response", odd, "m2@x"),
        headers={"content-type": "message/rfc822"},
    )
    # No phone or email at all: kept, failed in the sync log, never a silent loss.
    await client.post(
        path(other["callbackUrl"]),
        content=mime("alerts@someportal.in", "Hello", "Nothing to reach anyone by.", "m3@x"),
        headers={"content-type": "message/rfc822"},
    )
    await drain(worker)
    rows = {r["phone"]: r for r in await leads(client, owner)}
    karan = rows["+919988776655"]
    assert karan["contactName"] == "Karan Mehta" and karan["email"] == "karan.mehta@example.com"
    assert karan["source"] == "webhook"
    assert "Property ID: A12345" in karan["requirement"]
    assert "Budget: 85 Lac" in karan["requirement"] and "Area: Wakad" in karan["requirement"]
    assert "Check mapping" not in karan["requirement"]
    priya = rows["+919123456780"]
    assert priya["contactName"] == "Priya Singh" and "Product: MBA" in priya["requirement"]
    odd_lead = rows["+919845012345"]
    assert odd_lead["requirement"].startswith("Check mapping")
    assert "3BHK flat" in odd_lead["requirement"]
    other_state = await details(client, owner, other["id"])
    assert other_state["emails"] == 2 and other_state["unmapped"] == 2
    log = (
        await client.get(f"/v1/plugins/connections/{other['id']}/events", headers=owner.headers)
    ).json()
    assert any(e["status"] == "failed" for e in log)
    assert "Check mapping" in (await account(client, owner, other["id"]))["healthReason"]


async def test_portal_push_and_email_only_portals(
    client: httpx.AsyncClient, mailbox: Mailbox, worker: async_sessionmaker[AsyncSession]
) -> None:
    owner = await signup(client, mailbox)
    bricks = await connect(client, owner, "magicbricks")
    assert bricks["marketplace"]["guidedEmail"]["subject"].startswith("Please push our MagicBricks")
    pushed = await client.post(
        path(bricks["callbackUrl"]),
        json={
            "lead_id": "MB-9",
            "lead_name": "Rohit",
            "lead_phone": "9000012345",
            "project_name": "Green Acres",
            "locality": "Thane",
        },
    )
    assert pushed.text == "RECEIVED"
    exporters = await connect(client, owner, "exportersindia")
    assert exporters["marketplace"]["guidedEmail"] is None
    refused = await client.post(path(exporters["callbackUrl"]), json={"name": "x"})
    assert refused.status_code == 415
    await drain(worker)
    rohit = (await leads(client, owner))[0]
    assert rohit["phone"] == "+919000012345" and "Product: Green Acres" in rohit["requirement"]


def test_tokens_never_reach_logs() -> None:
    line = (
        '"GET /v1/ingest/marketplaces/AbC_123-xyz/SeCrEtToKeN_abc-123 HTTP/1.1" '
        "https://mapi.indiamart.com/wservce/crm/crmListing/v2/?glusr_crm_key=abc%2B1&start_time=1 "
        "https://www.tradeindia.com/utils/my_inquiry.html?userid=1&key=sekret&page_no=1"
    )
    clean = redact(line)
    assert "SeCrEtToKeN" not in clean and "abc%2B1" not in clean and "sekret" not in clean
    assert "/v1/ingest/marketplaces/AbC_123-xyz/[redacted]" in clean
    assert json.dumps(clean)
