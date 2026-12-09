"""Call intelligence loose ends: older telephony calls are filed for transcription from the
settings page (admins only, counted first, the company's rules applied, never twice, audited);
Activities shows a call's recording status; a DPDP access export holds the person's recorded
calls with their transcript and summary."""

from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from tests.conftest import Mailbox
from tests.test_call_intelligence import _rows, _work, _world
from tests.test_plugins import drain
from tests.test_plugins import worker as worker  # noqa: F401  (fixture)


def _range(days: int = 7) -> dict[str, str]:
    today = date.today()
    return {"from": (today - timedelta(days=days)).isoformat(), "to": today.isoformat()}


async def _forget_recordings(admin: AsyncEngine, *, events_too: bool = False) -> None:
    """As if the calls were logged before call transcription existed."""
    async with admin.begin() as db:
        await db.execute(text("DELETE FROM call_recordings"))
        if events_too:
            await db.execute(text("UPDATE raw_events SET payload = payload - 'call'"))


async def test_older_calls_are_counted_filed_once_and_audited(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path)
    owner = world.owner.headers
    await world.call("old-long", seconds=90)
    await world.call("old-short", seconds=10, CallFrom="09811100000")
    await world.call("old-nolink", seconds=80, CallFrom="09811100001", RecordingUrl="")
    await drain(worker)
    await _forget_recordings(admin_engine)
    assert await _rows(admin_engine, "SELECT id FROM call_recordings") == []

    # Admins only.
    assert (
        await client.get("/v1/call-intel/backfill", params=_range(), headers=world.rep)
    ).status_code == 403
    assert (
        await client.post("/v1/call-intel/backfill", json=_range(), headers=world.rep)
    ).status_code == 403
    # At most 90 days back; never the future.
    too_old = await client.get("/v1/call-intel/backfill", params=_range(91), headers=owner)
    assert too_old.status_code == 422
    ahead = {"from": date.today().isoformat(), "to": (date.today() + timedelta(1)).isoformat()}
    assert (
        await client.get("/v1/call-intel/backfill", params=ahead, headers=owner)
    ).status_code == 422

    # Transcription off: counted, not filed.
    off = await client.get("/v1/call-intel/backfill", params=_range(), headers=owner)
    assert off.status_code == 200, off.text
    assert off.json()["enabled"] is False
    refused = await client.post("/v1/call-intel/backfill", json=_range(), headers=owner)
    assert refused.status_code == 409

    await world.settings(minSeconds=30)
    shown = (await client.get("/v1/call-intel/backfill", params=_range(), headers=owner)).json()
    assert shown["withRecording"] == 2  # the call without a link carries no recording
    assert shown["toQueue"] == 1 and shown["skippedBySettings"] == 1
    assert shown["audioMinutes"] == 2 and shown["monthlyBudgetUsd"]

    ran = await client.post("/v1/call-intel/backfill", json=_range(), headers=owner)
    assert ran.status_code == 200, ran.text
    assert ran.json()["queued"] == 1 and ran.json()["toQueue"] == 0
    rows = await _rows(
        admin_engine,
        "SELECT status, source_url, provider, plugin_connection_id, answered, call_seconds"
        " FROM call_recordings",
    )
    assert rows == [
        ("waiting", "https://recordings.exotel.com/old-long.mp3", "exotel", rows[0][3], True, 90)
    ]
    assert rows[0][3] is not None  # the plugin's sign-in fetches it
    # Never twice.
    again = await client.post("/v1/call-intel/backfill", json=_range(), headers=owner)
    assert again.json()["queued"] == 0
    assert len(await _rows(admin_engine, "SELECT id FROM call_recordings")) == 1
    audit = await _rows(
        admin_engine,
        "SELECT details FROM audit_log WHERE action = 'calls.older_calls_queued' ORDER BY id",
    )
    assert [a[0]["queued"] for a in audit] == [1, 0] and audit[0][0]["skipped"] == 1

    # The worker transcribes it like a new call.
    await _work(worker)
    assert (await _rows(admin_engine, "SELECT status FROM call_recordings"))[0][0] == "done"


async def test_older_calls_without_their_webhook_use_the_activity_link(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path)
    await world.settings(whichCalls="all")
    await world.call("gone-event", seconds=45)
    await drain(worker)
    await _forget_recordings(admin_engine, events_too=True)
    ran = await client.post("/v1/call-intel/backfill", json=_range(), headers=world.owner.headers)
    assert ran.json()["queued"] == 1
    assert await _rows(admin_engine, "SELECT source_url, call_seconds FROM call_recordings") == [
        ("https://recordings.exotel.com/gone-event.mp3", 45)
    ]


async def test_activities_show_the_recording_and_the_export_holds_the_transcript(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path)
    owner = world.owner.headers
    await world.settings()
    await world.call("shown-call")
    await _work(worker)
    rec_id, activity_id, contact_id = (
        await _rows(admin_engine, "SELECT id, activity_id, contact_id FROM call_recordings")
    )[0]

    listed = await client.get(
        "/v1/activities", params={"scope": "all", "bucket": "done"}, headers=owner
    )
    assert listed.status_code == 200, listed.text
    call = next(a for a in listed.json() if a["id"] == str(activity_id))
    assert call["recording"] == {
        "id": str(rec_id),
        "status": "done",
        "statusLabel": "Done",
        "working": False,
    }
    one = (await client.get(f"/v1/activities/{activity_id}", headers=owner)).json()
    assert one["recording"]["id"] == str(rec_id)

    made = await client.post(
        "/v1/privacy/requests",
        headers=owner,
        json={
            "kind": "access",
            "requesterName": "Asha Rao",
            # The number the call came from, so the request matches the customer it is linked to.
            "requesterPhone": "09876543210",
            "contactId": str(contact_id),
        },
    )
    assert made.status_code == 201, made.text
    rid = made.json()["id"]
    await client.patch(f"/v1/privacy/requests/{rid}", headers=owner, json={"verified": True})
    got = await client.get(f"/v1/privacy/requests/{rid}/export", headers=owner)
    assert got.status_code == 200, got.text
    recordings = got.json()["data"]["callRecordings"]
    assert "audio" in recordings["note"] and len(recordings["calls"]) == 1
    exported = recordings["calls"][0]
    assert exported["transcript"][1]["text"] == "Haan ji, cotton poplin ka rate kya hai?"
    assert exported["summary"]["text"] == "Customer ko 2000 metre cotton poplin chahiye."
    assert exported["audio"] == "held" and "provider" not in exported["summary"]
