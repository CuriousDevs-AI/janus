"""Cloud telephony plugins: calls from new numbers become leads (as the account's lead setting
says), every call is logged on the customer with duration, agent and recording, and Exotel and
Smartflo call records are pulled as a fallback (provider HTTP mocked)."""

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.plugins.providers import mail_oauth, telephony
from janus_api.plugins.pulls import pull_once
from tests.conftest import Mailbox
from tests.helpers import Account, signup
from tests.test_plugins import connect, drain
from tests.test_plugins import worker as worker  # noqa: F401  (fixture)


async def activities(admin_engine: AsyncEngine, tenant_id: int) -> list[dict[str, Any]]:
    async with admin_engine.connect() as db:
        rows = await db.execute(
            text(
                "SELECT subject, description, duration_seconds, completed_at, due_at, lead_id, "
                "contact_id, assigned_to, priority, source FROM crm_activities "
                "WHERE tenant_id = :t AND kind = 'call' ORDER BY id"
            ),
            {"t": tenant_id},
        )
        return [dict(r._mapping) for r in rows]


async def ring(client: httpx.AsyncClient, url: str, params: dict[str, str]) -> httpx.Response:
    """Exotel's Passthru: a GET on the pasted URL (which carries the token) with the call."""
    given = httpx.URL(url)
    return await client.get(given.copy_with(query=None), params={**dict(given.params), **params})


async def leads(client: httpx.AsyncClient, owner: Account) -> list[dict[str, Any]]:
    return list((await client.get("/v1/leads", headers=owner.headers)).json())


async def lead_mode(client: httpx.AsyncClient, owner: Account, made: dict[str, Any], mode: str):  # type: ignore[no-untyped-def]
    response = await client.patch(
        f"/v1/plugins/connections/{made['id']}/calls",
        headers=owner.headers,
        json={"leadMode": mode},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_readers_follow_each_providers_fields() -> None:
    exo = telephony.normalize(
        "exotel",
        {
            "CallSid": "c1",
            "CallFrom": "09876543210",
            "CallTo": "08047000000",
            "Direction": "incoming",
            "CallType": "client-hangup",
            "DialWhomNumber": "09812345678",
        },
    )
    assert exo == {
        "call_id": "c1",
        "direction": "inbound",
        "customer": "09876543210",
        "business_number": "08047000000",
        "answered": False,
        "status": "client-hangup",
        "agent_phone": "09812345678",
    }
    pulled = telephony.normalize(
        "exotel",
        {
            "Sid": "c2",
            "From": "0987",
            "To": "0804",
            "Direction": "inbound",
            "Status": "completed",
            "Duration": "125",
            "RecordingUrl": "https://recordings.exotel.com/x.mp3",
        },
    )
    assert pulled and pulled["answered"] is True and pulled["duration"] == 125
    ozo = telephony.normalize(
        "ozonetel",
        {
            "data": json.dumps(
                [
                    {
                        "monitorUCID": "u1",
                        "CallerID": "9876543210",
                        "Status": "Answered",
                        "CallDuration": "00:02:05",
                        "AudioFile": "https://o.example/a.mp3",
                        "AgentName": "Ravi",
                        "Type": "inbound",
                    },
                    {"AgentID": "x"},
                ]
            )
        },
    )
    assert ozo and ozo["duration"] == 125 and ozo["agent_name"] == "Ravi"
    assert ozo["recording_url"] == "https://o.example/a.mp3" and ozo["answered"] is True
    know = telephony.normalize(
        "knowlarity",
        {
            "uuid": "k1",
            "Call_Type": "Incoming",
            "caller_id": "+919876543210",
            "business_call_type": "Agent Missed",
            "resource_url": "http://insecure/rec.mp3",
        },
    )
    assert know and know["answered"] is False and "recording_url" not in know  # https only
    assert telephony.seconds("bad") is None and telephony.seconds(99999) == 86400


async def test_new_caller_becomes_lead_then_calls_are_logged(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE users SET phone = '+91 98123 45678' WHERE id = :u"), {"u": owner.user_id}
        )
    exotel = await connect(client, owner, "exotel")
    url = exotel["callbackUrl"]
    answered = {
        "CallSid": "call-a",
        "CallFrom": "09876543210",
        "CallTo": "08047000000",
        "Direction": "incoming",
        "CallType": "completed",
        "DialCallDuration": "65",
        "DialWhomNumber": "09812345678",
        "RecordingUrl": "https://recordings.exotel.com/a.mp3",
    }
    assert (await ring(client, url, answered)).status_code == 200
    await drain(worker)
    made = await leads(client, owner)
    assert len(made) == 1 and made[0]["source"] == "phone_call"
    assert made[0]["recordingUrl"] == "https://recordings.exotel.com/a.mp3"
    assert made[0]["ownerId"] == str(owner.user_id)  # the agent, matched by phone
    logged = await activities(admin_engine, owner.tenant_id)
    assert logged[0]["subject"] == "Incoming call (1m 05s)"
    assert logged[0]["duration_seconds"] == 65 and logged[0]["completed_at"] is not None
    assert "Recording: https://recordings.exotel.com/a.mp3" in logged[0]["description"]
    assert logged[0]["assigned_to"] == owner.user_id and logged[0]["lead_id"] is not None

    # The same customer calls again and nobody answers: no second lead, a call-back to-do.
    missed = {**answered, "CallSid": "call-b", "CallType": "client-hangup"}
    missed.pop("DialCallDuration")
    assert (await ring(client, url, missed)).status_code == 200
    await drain(worker)
    assert len(await leads(client, owner)) == 1
    logged = await activities(admin_engine, owner.tenant_id)
    assert len(logged) == 2
    assert logged[1]["subject"] == "Call back: missed call from 09876543210"
    assert logged[1]["completed_at"] is None and logged[1]["due_at"] is not None
    assert logged[1]["priority"] == "high" and logged[1]["lead_id"] == logged[0]["lead_id"]

    # "Missed only": an answered call from a new number is not a lead (and not a customer).
    assert (await lead_mode(client, owner, exotel, "missed"))["leadMode"] == "missed"
    other = {**answered, "CallSid": "call-c", "CallFrom": "09811111111"}
    await ring(client, url, other)
    await drain(worker)
    assert len(await leads(client, owner)) == 1
    log = (
        await client.get(f"/v1/plugins/connections/{exotel['id']}/events", headers=owner.headers)
    ).json()
    assert log[0]["result"] == "call_skipped"
    # …but a missed one from a new number is.
    await ring(client, url, {**missed, "CallSid": "call-d", "CallFrom": "09822222222"})
    await drain(worker)
    assert len(await leads(client, owner)) == 2
    # A repeat delivery of the same call is recognised.
    again = await ring(client, url, {**missed, "CallSid": "call-d", "CallFrom": "09822222222"})
    assert again.json()["duplicate"] is True


async def test_outgoing_calls_only_with_all_and_ozonetel_form(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    myop = await connect(client, owner, "myoperator")
    path = httpx.URL(myop["callbackUrl"]).path
    headers = {"X-Janus-Token": myop["secret"]}
    outgoing = {
        "event_id": "e1",
        "session_id": "s1",
        "channel": "call",
        "event_type": "call.end",
        "direction": "outgoing",
        "customer_identifier": "+919876543210",
        "payload": {"duration": 40, "legs": [{"dial_status": "ANSWER"}]},
    }
    assert (await client.post(path, json=outgoing, headers=headers)).json() == {}
    await drain(worker)
    assert await leads(client, owner) == []
    await lead_mode(client, owner, myop, "all")
    response = await client.post(path, json=outgoing, headers=headers)
    assert response.status_code == 200 and response.json()["duplicate"] is False
    await drain(worker)
    assert len(await leads(client, owner)) == 1
    logged = await activities(admin_engine, owner.tenant_id)
    assert logged[0]["subject"] == "Outgoing call (40s)"
    # call.summary names the agent afterwards: the call is given to them.
    summary = {
        **outgoing,
        "event_id": "e2",
        "event_type": "call.summary",
        "payload": {"agent": {"email": owner.email, "name": "Owner"}},
    }
    assert (await client.post(path, json=summary, headers=headers)).status_code == 200
    await drain(worker)
    assert len(await leads(client, owner)) == 1
    log = (
        await client.get(f"/v1/plugins/connections/{myop['id']}/events", headers=owner.headers)
    ).json()
    assert log[0]["result"] == "call_agent_noted"

    ozo = await connect(client, owner, "ozonetel")
    assert ozo["callbackUrl"].endswith(f"?token={ozo['secret']}")
    data = json.dumps(
        {
            "monitorUCID": "u-9",
            "CallerID": "9811122233",
            "Status": "NotAnswered",
            "AudioFile": "https://ozonetel.example/u-9.mp3",
            "Type": "InBound",
        }
    )
    posted = await client.post(
        ozo["callbackUrl"],
        content=str(httpx.QueryParams({"data": data})).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert posted.status_code == 200, posted.text
    await drain(worker)
    made = [lead for lead in await leads(client, owner) if lead["recordingUrl"]]
    assert made and made[0]["recordingUrl"] == "https://ozonetel.example/u-9.mp3"
    missed = (await activities(admin_engine, owner.tenant_id))[-1]
    assert missed["subject"].startswith("Call back: missed call")


async def test_smartflo_token_in_body(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
) -> None:
    owner = await signup(client, mailbox)
    tata = await connect(client, owner, "tata_tele")
    path = httpx.URL(tata["callbackUrl"]).path
    call = {
        "event_id": "t-1",
        "phone": "+919876543210",
        "direction": "inbound",
        "call_status": "missed",
        "agent_number": "",
    }
    bad = await client.post(path, json={**call, "janus_token": "wrong"})
    assert bad.status_code == 401
    good = await client.post(path, json={**call, "janus_token": tata["secret"]})
    assert good.status_code == 200, good.text
    await drain(worker)
    assert len(await leads(client, owner)) == 1


async def test_exotel_call_log_is_pulled_and_deduplicated(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []
    record = {
        "Sid": "pulled-1",
        "From": "09876543210",
        "To": "08047000000",
        "Direction": "inbound",
        "Status": "completed",
        "Duration": "30",
        "DateCreated": "2026-11-30 10:00:00",
    }

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.host == "api.in.exotel.com"
        assert request.headers["Authorization"].startswith("Basic ")
        if request.headers["Authorization"] == "Basic " + "d3Jvbmc6d3Jvbmc=":
            return httpx.Response(401)
        live = {"Status": "in-progress", "Sid": "live", "From": "0981", "Direction": "inbound"}
        return httpx.Response(200, json={"Calls": [record, live], "Metadata": {}})

    monkeypatch.setattr(mail_oauth, "transport", httpx.MockTransport(respond))
    owner = await signup(client, mailbox)
    exotel = await connect(client, owner, "exotel")
    base = f"/v1/plugins/connections/{exotel['id']}/calls"
    keys = {
        "apiKey": "wrong",
        "apiToken": "wrong",
        "accountSid": "acme1",
        "subdomain": "api.in.exotel.com",
    }
    refused = await client.patch(base, headers=owner.headers, json={"exotel": keys})
    assert refused.status_code == 422 and "refused" in refused.json()["error"]["message"]
    evil = await client.patch(
        base, headers=owner.headers, json={"exotel": {**keys, "subdomain": "169.254.169.254"}}
    )
    assert evil.json()["error"]["code"] == "api_host_invalid"
    keys.update(apiKey="key-123", apiToken="tok-secret-9")
    saved = await client.patch(base, headers=owner.headers, json={"exotel": keys})
    assert saved.status_code == 200, saved.text
    assert saved.json()["apiConnected"] and "acme1" in saved.json()["apiDetail"]
    async with admin_engine.connect() as db:
        stored = await db.scalar(text("SELECT credentials_encrypted FROM plugin_connections"))
        config = await db.scalar(text("SELECT config::text FROM plugin_connections"))
    assert "tok-secret-9" not in (stored or "") and "tok-secret-9" not in config

    assert await pull_once(worker)
    assert not await pull_once(worker)  # not due again for ten minutes
    await drain(worker)
    made = await leads(client, owner)
    assert len(made) == 1  # the in-progress call is left for a later pull
    # The same call by Passthru afterwards is recognised by its CallSid.
    again = await ring(
        client,
        exotel["callbackUrl"],
        {"CallSid": "pulled-1", "CallFrom": "09876543210", "CallType": "completed"},
    )
    assert again.json()["duplicate"] is True
    status = (await client.get(base, headers=owner.headers)).json()
    assert status["lastPullAt"] and status["pullProblem"] is None
    removed = await client.patch(base, headers=owner.headers, json={"removeApi": True})
    assert removed.json()["apiConnected"] is False
