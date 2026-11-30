"""In-app browser calls recorded with the customer's consent (calls/recording.py).

The company switches recording on; each call says so to both sides; the customer agrees or talks
without recording; only an agreed call's audio is taken, from the agent who made the call, as
WebM, Ogg or MP4 audio up to 50 MB; it becomes a call activity and a waiting recording that the
worker transcribes, with the agent on the left channel and the customer on the right."""

from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.callintel import speech
from janus_api.calls import recording
from tests.conftest import Mailbox
from tests.helpers import accept_new, invite, signup
from tests.test_call_intelligence import World, _rows, _stereo, _work, _world
from tests.test_plugins import worker as worker  # noqa: F401  (fixture)

WEBM = b"\x1aE\xdf\xa3" + b"browser-call-audio" * 10
H = dict[str, str]


async def _lead(client: httpx.AsyncClient, headers: H, key: str, phone: str) -> dict[str, Any]:
    made = await client.post(
        "/v1/leads",
        headers={**headers, "Idempotency-Key": key},
        json={"name": "Meera Traders", "phone": phone},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


async def _call(client: httpx.AsyncClient, headers: H, contact: str) -> tuple[dict[str, Any], str]:
    started = await client.post(f"/v1/contacts/{contact}/calls/browser", headers=headers)
    assert started.status_code == 201, started.text
    body = started.json()
    return body["call"], body["link"].rsplit("/call/", 1)[1]


async def _upload(
    client: httpx.AsyncClient, headers: H, call_id: str, data: bytes, mime: str = "audio/webm"
) -> httpx.Response:
    return await client.post(
        f"/v1/calls/{call_id}/recording",
        headers={**headers, "Content-Type": mime},
        content=data,
    )


async def test_recording_needs_the_setting_and_the_customers_yes(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path)
    lead = await _lead(client, world.rep, "rec-lead", "9876500001")
    contact = lead["customerId"]

    # Off by default: the call says so, the customer joins without being asked, nothing is taken.
    saved = await world.settings()
    assert saved["recordBrowserCalls"] is False
    call, token = await _call(client, world.rep, contact)
    assert call["recording"] == "off"
    view = (await client.get(f"/v1/public/calls/{token}")).json()
    assert view["recording"] == {
        "asked": False,
        "notice": None,
        "noticeVersion": None,
        "consent": None,
    }
    assert (await client.post(f"/v1/public/calls/{token}/join")).status_code == 204
    refused = await _upload(client, world.rep, call["id"], WEBM)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "recording_off"

    # Switched on by an admin (audited); a rep cannot change it.
    assert (
        await client.put(
            "/v1/call-intel/settings",
            headers=world.rep,
            json={"enabled": True, "recordBrowserCalls": True},
        )
    ).status_code == 403
    saved = await world.settings(recordBrowserCalls=True)
    assert saved["recordBrowserCalls"] is True
    audit = await _rows(
        admin_engine,
        "SELECT details FROM audit_log WHERE action = 'calls.transcription_settings_updated'"
        " ORDER BY id DESC LIMIT 1",
    )
    assert audit[0][0]["record_browser_calls"] is True

    # The customer is told and must choose before joining.
    call, token = await _call(client, world.rep, contact)
    assert call["recording"] == "asked"
    view = (await client.get(f"/v1/public/calls/{token}")).json()
    assert view["recording"]["asked"] is True and view["recording"]["consent"] is None
    assert "records this call" in view["recording"]["notice"]
    assert view["recording"]["noticeVersion"] == recording.NOTICE_VERSION
    silent = await client.post(f"/v1/public/calls/{token}/join")
    assert silent.status_code == 422
    assert silent.json()["error"]["code"] == "recording_consent_required"
    wrong = await client.post(f"/v1/public/calls/{token}/join", json={"recording": "maybe"})
    assert wrong.status_code == 422

    # They decline: the call goes on, the agent is told, and nothing can be uploaded.
    declined = await client.post(f"/v1/public/calls/{token}/join", json={"recording": "declined"})
    assert declined.status_code == 204
    listed = (await client.get(f"/v1/contacts/{contact}/calls", headers=world.rep)).json()
    assert listed[0]["status"] == "live" and listed[0]["recording"] == "declined"
    no = await _upload(client, world.rep, call["id"], WEBM)
    assert no.status_code == 409 and no.json()["error"]["code"] == "no_recording_consent"
    assert await _rows(admin_engine, "SELECT id FROM call_recordings") == []
    log = await _rows(
        admin_engine,
        "SELECT purpose, action, source, notice_version FROM crm_consent_events"
        " WHERE contact_id = :c ORDER BY id",
        c=int(contact),
    )
    assert log == [("call_recording", "withdrawn", "browser_call", recording.NOTICE_VERSION)]
    await client.post(f"/v1/calls/{call['id']}/end", headers=world.rep)

    # Agreed, then taken back during the call: nothing can be uploaded, and the log shows both.
    call, token = await _call(client, world.rep, contact)
    await client.post(f"/v1/public/calls/{token}/join", json={"recording": "agreed"})
    back = await client.post(f"/v1/public/calls/{token}/recording", json={"recording": "declined"})
    assert back.status_code == 204
    stopped = await _upload(client, world.rep, call["id"], WEBM)
    assert stopped.status_code == 409
    actions = await _rows(
        admin_engine,
        "SELECT action FROM crm_consent_events WHERE contact_id = :c ORDER BY id",
        c=int(contact),
    )
    assert [a for (a,) in actions] == ["withdrawn", "granted", "withdrawn"]
    await client.post(f"/v1/calls/{call['id']}/end", headers=world.rep)
    after = await client.post(f"/v1/public/calls/{token}/recording", json={"recording": "agreed"})
    assert after.status_code == 404  # the link has ended


async def test_an_agreed_call_is_uploaded_and_transcribed(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path)
    await world.settings(recordBrowserCalls=True, minSeconds=0)
    lead = await _lead(client, world.rep, "agreed-lead", "9876500002")
    contact = lead["customerId"]
    call, token = await _call(client, world.rep, contact)
    agreed = await client.post(f"/v1/public/calls/{token}/join", json={"recording": "agreed"})
    assert agreed.status_code == 204
    consent = await _rows(
        admin_engine,
        "SELECT recording_consent, recording_consent_at, recording_notice_version"
        " FROM customer_calls WHERE id = :i",
        i=int(call["id"]),
    )
    assert consent[0][0] == "agreed" and consent[0][1] is not None
    assert consent[0][2] == recording.NOTICE_VERSION
    log = await _rows(
        admin_engine,
        "SELECT purpose, action, source FROM crm_consent_events WHERE contact_id = :c",
        c=int(contact),
    )
    assert log == [("call_recording", "granted", "browser_call")]

    # Not before the call has ended … unless the agent's tab closed: then the call ends here.
    ended = await client.post(f"/v1/calls/{call['id']}/end", headers=world.rep)
    assert ended.status_code == 200
    saved = await _upload(client, world.rep, call["id"], WEBM)
    assert saved.status_code == 201, saved.text
    again = await _upload(client, world.rep, call["id"], WEBM)
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_recorded"

    row = (
        await _rows(
            admin_engine,
            "SELECT status, source, provider, agent_id, lead_id, contact_id, mime_type,"
            " size_bytes, storage_key, activity_id, answered FROM call_recordings",
        )
    )[0]
    assert row[:3] == ("waiting", "browser", "janus_browser")
    assert row[3] == world.rep_id and row[4] == int(lead["id"]) and row[5] == int(contact)
    assert row[6] == "audio/webm" and row[7] == len(WEBM) and row[10] is True
    assert (tmp_path / row[8]).read_bytes() == WEBM
    activity = (
        await _rows(
            admin_engine,
            "SELECT kind, assigned_to, lead_id, contact_id, completed_at FROM crm_activities"
            " WHERE id = :i",
            i=row[9],
        )
    )[0]
    assert activity[0] == "call" and activity[1] == world.rep_id and activity[2] == int(lead["id"])
    assert activity[4] is not None
    linked = (await client.get(f"/v1/contacts/{contact}/calls", headers=world.rep)).json()[0]
    assert linked["recording"] == "agreed" and linked["recordingId"] == saved.json()["recordingId"]
    audit = await _rows(
        admin_engine, "SELECT details FROM audit_log WHERE action = 'calls.browser_recording_saved'"
    )
    assert audit and audit[0][0]["bytes"] == len(WEBM)

    # The worker transcribes and summarises it like a telephony recording.
    await _work(worker)
    done = (await _rows(admin_engine, "SELECT status, segments, summary FROM call_recordings"))[0]
    assert done[0] == "done" and done[1] and done[2]["text"]
    transcribe = next(r for r in world.ai_requests if r.url.path.endswith("transcriptions"))
    assert b'filename="call.webm"' in transcribe.content

    # It shows in Recorded calls on the lead and the customer, as a Janus browser call.
    for query in (f"lead_id={lead['id']}", f"contact_id={contact}"):
        listed = (await client.get(f"/v1/call-intel/calls?{query}", headers=world.rep)).json()
        assert len(listed) == 1 and listed[0]["providerName"] == "Janus browser call"
        assert listed[0]["status"] == "done" and listed[0]["hasAudio"]


async def test_upload_limits_and_who_may_upload(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path)
    await world.settings(recordBrowserCalls=True)
    lead = await _lead(client, world.rep, "limit-lead", "9876500003")
    call, token = await _call(client, world.rep, lead["customerId"])
    await client.post(f"/v1/public/calls/{token}/join", json={"recording": "agreed"})

    # Another rep in the company, the owner, and another company: none may upload this call.
    other = await accept_new(client, await invite(client, mailbox, world.owner, "rep2@example.com"))
    stranger = await signup(client, mailbox, "other@example.com")
    for headers in (other, world.owner.headers, stranger.headers):
        assert (await _upload(client, headers, call["id"], WEBM)).status_code == 404

    # Audio only, checked by its first bytes; not empty; at most 50 MB.
    mp3 = await _upload(client, world.rep, call["id"], b"ID3" + b"x" * 50, "audio/mpeg")
    assert mp3.status_code == 415
    lying = await _upload(client, world.rep, call["id"], b"ID3" + b"x" * 50, "audio/webm")
    assert lying.status_code == 415
    page = await _upload(client, world.rep, call["id"], b"<html>hi</html>", "text/html")
    assert page.status_code == 415
    assert (await _upload(client, world.rep, call["id"], b"")).status_code == 422
    monkeypatch.setattr(recording, "MAX_BYTES", 100)
    big = await _upload(client, world.rep, call["id"], WEBM + b"\0" * 200)
    assert big.status_code == 413
    assert await _rows(admin_engine, "SELECT id FROM call_recordings") == []
    monkeypatch.setattr(recording, "MAX_BYTES", 50 * 1024 * 1024)

    # The agent's tab closed mid-call: the upload ends the call and keeps what was recorded.
    ogg = await _upload(
        client, world.rep, call["id"], b"OggS" + b"\0" * 40, "audio/ogg;codecs=opus"
    )
    assert ogg.status_code == 201, ogg.text
    state = await _rows(
        admin_engine,
        "SELECT status, outcome FROM customer_calls WHERE id = :i",
        i=int(call["id"]),
    )
    assert state[0] == ("ended", "connected")
    assert (await _rows(admin_engine, "SELECT mime_type FROM call_recordings"))[0][0] == "audio/ogg"

    # Switched off after the call: nothing more is taken.
    call2, token2 = await _call(client, world.rep, lead["customerId"])
    await client.post(f"/v1/public/calls/{token2}/join", json={"recording": "agreed"})
    await world.settings(recordBrowserCalls=False)
    off = await _upload(client, world.rep, call2["id"], WEBM)
    assert off.status_code == 409 and off.json()["error"]["code"] == "recording_off"


def _encoded(wav: Path, out: Path) -> bytes | None:
    """The stereo test call as Opus in WebM, as a browser's MediaRecorder makes it."""
    if speech.FFMPEG is None:
        return None
    import subprocess

    done = subprocess.run(
        [speech.FFMPEG, "-v", "error", "-y", "-i", str(wav), "-c:a", "libopus", str(out)],
        capture_output=True,
        check=False,
    )
    return out.read_bytes() if done.returncode == 0 and out.exists() else None


async def test_the_agent_is_the_left_channel_and_the_customer_the_right(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ffmpeg, ffprobe = speech.FFMPEG, speech.FFPROBE
    audio = _encoded(_stereo_file(tmp_path), tmp_path / "call.webm")
    if audio is None:
        pytest.skip("ffmpeg with Opus is not installed")
    world: World = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path / "store")
    monkeypatch.setattr(speech, "FFMPEG", ffmpeg)
    monkeypatch.setattr(speech, "FFPROBE", ffprobe)
    world.heard = [
        [{"start": 0.0, "end": 1.0, "text": "Namaste ji, rate bata deta hoon."}],
        [{"start": 0.5, "end": 1.8, "text": "Haan, kitna discount milega?"}],
    ]
    # The model is told who spoke; whatever it answers, the channels decide.
    world.summary = {**world.summary, "labels": ["C", "A"]}
    await world.settings(recordBrowserCalls=True, minSeconds=0)
    lead = await _lead(client, world.rep, "stereo-lead", "9876500004")
    call, token = await _call(client, world.rep, lead["customerId"])
    await client.post(f"/v1/public/calls/{token}/join", json={"recording": "agreed"})
    await client.post(f"/v1/calls/{call['id']}/end", headers=world.rep)
    assert (await _upload(client, world.rep, call["id"], audio)).status_code == 201
    await _work(worker)
    row = (
        await _rows(
            admin_engine, "SELECT status, channels, speaker_method, segments FROM call_recordings"
        )
    )[0]
    assert row[0] == "done" and row[1] == 2 and row[2] == "channels"
    assert [(s["speaker"], s["text"][:5]) for s in row[3]] == [
        ("agent", "Namas"),
        ("customer", "Haan,"),
    ]
    prompt = world.chat[0]["messages"]
    assert "Agent (the salesperson) or Customer" in prompt[0]["content"]
    assert "Agent 00:00" in prompt[1]["content"] and "Customer 00:00" in prompt[1]["content"]


def _stereo_file(tmp_path: Path) -> Path:
    path = tmp_path / "call.wav"
    _stereo(path)
    return path
