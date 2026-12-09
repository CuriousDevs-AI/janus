"""Call intelligence: a telephony call's recording is fetched (never from a private address),
transcribed as spoken (Hinglish kept), summarised with the company's key, measured by rules, and
shown only to people who may see the call. Follow-ups are approval cards, never done on their own.
Erasing a person removes their recordings; audio past the company's retention is removed. The AI
provider and the recording host are mocked at HTTP level (no real network)."""

import json
import math
import struct
import wave
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.business import webhooks
from janus_api.callintel import insights, intake, jobs, speech
from janus_api.core import blobstore
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup
from tests.test_ai import provider_transport
from tests.test_plugin_telephony import ring
from tests.test_plugins import connect, drain
from tests.test_plugins import worker as worker  # noqa: F401  (fixture)

H = dict[str, str]
NEXT_YEAR = f"{date.today().year + 1}-01-15"
PUBLIC = "93.184.216.34"
TRACKERS = [
    {"name": "Price", "phrases": ["price", "rate", "कीमत"]},
    {"name": "Discount", "phrases": ["discount", "chhoot"]},
]
HEARD = [
    {"id": 0, "start": 0.0, "end": 3.0, "text": "Namaste, Janus Textiles se Rahul bol raha hoon."},
    {"id": 1, "start": 3.5, "end": 7.0, "text": "Haan ji, cotton poplin ka rate kya hai?"},
    {
        "id": 2,
        "start": 7.5,
        "end": 15.0,
        "text": "Um, 2000 metre pe 180 rupaye, discount bhi milega.",
    },
    {
        "id": 3,
        "start": 15.5,
        "end": 19.0,
        "text": "Theek hai, kal quotation bhej dijiye. कीमत final?",
    },
]


# ── Rules: the insights maths ─────────────────────────────────────────────────────────────────


def test_insights_are_counted_by_rules() -> None:
    segments = [
        {"start": 0, "end": 10, "speaker": "agent", "text": "Um, hello, what is your budget?"},
        {"start": 11, "end": 20, "speaker": "agent", "text": "Our rate is good. Kitna chahiye"},
        {"start": 21, "end": 25, "speaker": "customer", "text": "Price thoda kam karo, discount?"},
        {"start": 26, "end": 30, "speaker": "agent", "text": "Hmm, कीमत पर बात करते हैं"},
        {"start": 40, "end": 41, "speaker": None, "text": "uh"},
    ]
    got = insights.measure(segments, TRACKERS)
    assert got["agentSeconds"] == 23 and got["customerSeconds"] == 4
    assert got["agentTalkPercent"] == round(100 * 23 / 27)
    # 0-10 and 11-20 are one stretch (a one-second pause): 20 seconds.
    assert got["longestAgentSeconds"] == 20 and got["longestCustomerSeconds"] == 4
    # "what … ?" and "Kitna" (a Hinglish question word, no mark).
    assert got["agentQuestions"] == 2 and got["customerQuestions"] == 1
    assert got["fillerWords"] == 3  # um, hmm, uh
    hits = {h["name"]: h for h in got["trackers"]}
    assert hits["Price"]["count"] == 3  # rate, Price, कीमत
    assert hits["Price"]["by"] == {"agent": 2, "customer": 1, "unknown": 0}
    assert hits["Discount"]["count"] == 1 and hits["Discount"]["at"] == [21.0]
    # Whole words only: "prices" or "pricelist" are not "price".
    assert (
        insights.measure([{"start": 0, "end": 1, "text": "pricelist"}], TRACKERS)["trackers"] == []
    )
    unlabelled = insights.measure([{"start": 0, "end": 5, "text": "rate?"}], TRACKERS)
    assert unlabelled["agentTalkPercent"] is None and unlabelled["questions"] == 1


# ── Fetching: public internet only, the provider's sign-in only to the provider ──────────────


async def test_fetch_refuses_private_addresses_and_keeps_sign_in_to_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []
    lookups = {"recordings.exotel.com": [PUBLIC], "inside.example.com": ["10.0.0.7"]}

    async def resolve(host: str, port: int) -> list[str]:
        return lookups.get(host, [PUBLIC])

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers["host"] == "recordings.exotel.com":
            return httpx.Response(302, headers={"location": "https://store.example.net/a.mp3"})
        if request.headers["host"] == "login.example.net":
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>")
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=b"ID3audio")

    monkeypatch.setattr(webhooks, "RESOLVE", resolve)
    monkeypatch.setattr(intake, "TRANSPORT", httpx.MockTransport(serve))
    auth = httpx.BasicAuth("key", "token")

    for url in (
        "https://10.0.0.5/a.mp3",
        "https://localhost/a.mp3",
        "http://recordings.exotel.com/a.mp3",
        "https://inside.example.com/a.mp3",
    ):
        with pytest.raises(intake.FetchError) as caught:
            await intake.fetch(url, "exotel", auth, {})
        assert caught.value.status == "unreachable" and not caught.value.retry
    assert seen == []  # Nothing was ever requested.

    got = await intake.fetch("https://recordings.exotel.com/a.mp3", "exotel", auth, {})
    assert got.data == b"ID3audio" and got.mime == "audio/mpeg"
    first, second = seen
    assert str(first.url).startswith(f"https://{PUBLIC}/")  # the checked address
    assert first.headers["authorization"].startswith("Basic ")
    assert "authorization" not in second.headers  # never to a host a redirect names

    lookups["store.example.net"] = ["192.168.1.4"]
    with pytest.raises(intake.FetchError):
        await intake.fetch("https://recordings.exotel.com/a.mp3", "exotel", auth, {})
    with pytest.raises(intake.FetchError) as page:
        await intake.fetch("https://login.example.net/a.mp3", "ozonetel", None, {})
    assert "web page" in page.value.reason


# ── The whole way through ─────────────────────────────────────────────────────────────────────


class World:
    def __init__(self, client: httpx.AsyncClient, owner: Account, rep: H, rep_id: int) -> None:
        self.client, self.owner, self.rep, self.rep_id = client, owner, rep, rep_id
        self.exotel: dict[str, Any] = {}
        self.ai_requests: list[httpx.Request] = []
        self.chat: list[dict[str, Any]] = []
        self.summary: dict[str, Any] = {
            "labels": ["A", "C", "A", "C"],
            "summary": "Customer ko 2000 metre cotton poplin chahiye.",
            "needs": ["2000 metres cotton poplin"],
            "objections": ["Wants a lower rate"],
            "next_steps": [{"text": "Send quotation", "due": NEXT_YEAR}],
            "sentiment": "positive",
            "follow_up_task": {"title": "Send quotation", "kind": "call", "due": None},
            "whatsapp_draft": "Namaste ji, quotation bhej raha hoon.",
        }
        self.heard: list[list[dict[str, Any]]] = []

    async def settings(self, **values: Any) -> dict[str, Any]:
        body = {"enabled": True, "minSeconds": 30, "trackers": TRACKERS, **values}
        saved = await self.client.put(
            "/v1/call-intel/settings", headers=self.owner.headers, json=body
        )
        assert saved.status_code == 200, saved.text
        return dict(saved.json())

    async def call(self, sid: str, seconds: int = 65, **extra: str) -> None:
        params = {
            "CallSid": sid,
            "CallFrom": extra.pop("CallFrom", "09876543210"),
            "CallTo": "08047000000",
            "Direction": "incoming",
            "CallType": "completed",
            "DialCallDuration": str(seconds),
            "DialWhomNumber": "09812345678",
            "RecordingUrl": f"https://recordings.exotel.com/{sid}.mp3",
            **extra,
        }
        assert (await ring(self.client, self.exotel["callbackUrl"], params)).status_code == 200


def _ai(world: World) -> Any:
    def respond(request: httpx.Request) -> httpx.Response:
        world.ai_requests.append(request)
        if request.url.path.endswith("/audio/transcriptions"):
            segments = world.heard.pop(0) if world.heard else HEARD
            return httpx.Response(
                200,
                json={
                    "text": " ".join(s["text"] for s in segments),
                    "language": "hindi",
                    "duration": 19.0,
                    "segments": segments,
                },
            )
        world.chat.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "c1",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": json.dumps(world.summary)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            },
        )

    return respond


async def _world(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    key: bool = True,
) -> World:
    owner = await signup(client, mailbox)
    rep_account = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    async with admin.begin() as db:
        rep_id = int(
            await db.scalar(
                text(
                    "UPDATE users SET name = 'Rahul Verma', phone = '+91 98123 45678'"
                    " WHERE email = 'rep@example.com' RETURNING id"
                )
            )
        )
    world = World(client, owner, rep_account, rep_id)
    world.exotel = await connect(client, owner, "exotel")

    async def resolve(host: str, port: int) -> list[str]:
        return [PUBLIC]

    def audio(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "audio/mpeg"}, content=b"ID3-call-audio"
        )

    monkeypatch.setattr(webhooks, "RESOLVE", resolve)
    monkeypatch.setattr(intake, "TRANSPORT", httpx.MockTransport(audio))
    monkeypatch.setattr(speech, "FFMPEG", None)
    monkeypatch.setattr(speech, "FFPROBE", None)
    monkeypatch.setattr(blobstore, "UPLOAD_DIR", str(tmp_path))
    provider_transport(monkeypatch, _ai(world))
    if key:
        saved = await client.put(
            "/v1/ai/credentials/openai",
            headers=owner.headers,
            json={"model": "gpt-4o-mini", "apiKey": "provider-key-1234"},
        )
        assert saved.status_code == 200, saved.text
    return world


async def _work(worker: async_sessionmaker[AsyncSession]) -> None:  # noqa: F811
    await drain(worker)
    while await jobs.process_once(worker):
        pass


async def _rows(admin: AsyncEngine, sql: str, **params: Any) -> list[Any]:
    async with admin.connect() as db:
        return list((await db.execute(text(sql), params)).all())


async def test_a_call_is_fetched_transcribed_summarised_and_shown(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path)
    saved = await world.settings()
    assert saved["speech"] == {
        "ready": True,
        "provider": "openai",
        "model": "whisper-1",
        "message": None,
    }
    audit = await _rows(
        admin_engine,
        "SELECT details FROM audit_log WHERE action = 'calls.transcription_settings_updated'",
    )
    assert audit and audit[0][0]["trackers"] == 2
    steps: list[str] = []
    original = jobs._save

    async def spy(factory: Any, tenant_id: int, row_id: int, **values: Any) -> None:
        if "status" in values:
            steps.append(str(values["status"]))
        await original(factory, tenant_id, row_id, **values)

    monkeypatch.setattr(jobs, "_save", spy)
    await world.call("call-a")
    await drain(worker)
    waiting = await _rows(admin_engine, "SELECT status, source_url FROM call_recordings")
    assert waiting == [("waiting", "https://recordings.exotel.com/call-a.mp3")]
    while await jobs.process_once(worker):
        pass
    assert steps == ["fetching", "transcribing", "summarizing", "done"]

    # Transcribed as spoken: Hinglish and Hindi kept, never translated, language left to the model.
    speech_call = next(r for r in world.ai_requests if r.url.path.endswith("transcriptions"))
    assert speech_call.url.path == "/v1/audio/transcriptions"
    form = speech_call.content
    assert b"whisper-1" in form and b'name="language"' not in form and b"translat" not in form
    assert "simple English" in world.chat[0]["messages"][0]["content"]  # the default
    row = (
        await _rows(
            admin_engine,
            "SELECT status, segments, summary, insights, speaker_method, storage_key, reason"
            " FROM call_recordings",
        )
    )[0]
    status, segments, said, measured, method, key, reason = row
    assert status == "done" and reason is None and method == "estimated"
    assert segments[1]["text"] == "Haan ji, cotton poplin ka rate kya hai?"
    assert segments[3]["text"].endswith("कीमत final?")
    assert [s["speaker"] for s in segments] == ["agent", "customer", "agent", "customer"]
    assert said["text"] == "Customer ko 2000 metre cotton poplin chahiye."
    assert said["followUp"] == {"title": "Send quotation", "kind": "call", "due": None}
    assert said["nextSteps"] == [{"text": "Send quotation", "due": NEXT_YEAR}]
    assert measured["agentTalkPercent"] == 60  # 10.5 of 17.5 seconds
    assert {h["name"]: h["count"] for h in measured["trackers"]} == {"Price": 2, "Discount": 1}
    assert (tmp_path / key).read_bytes() == b"ID3-call-audio"
    usage = await _rows(admin_engine, "SELECT feature, status FROM ai_usage ORDER BY id")
    assert ("call_transcribe", "succeeded") in usage and ("call_summary", "succeeded") in usage
    # The model proposed a task and a message: nothing was made or sent.
    assert await _rows(admin_engine, "SELECT id FROM ai_actions") == []
    assert len(await _rows(admin_engine, "SELECT id FROM crm_activities")) == 1

    # The rep whose call it was sees it on the lead, with the player, transcript and summary.
    lead_id = (await _rows(admin_engine, "SELECT id FROM leads"))[0][0]
    listed = (await client.get(f"/v1/call-intel/calls?lead_id={lead_id}", headers=world.rep)).json()
    assert len(listed) == 1 and listed[0]["status"] == "done" and listed[0]["hasAudio"]
    assert listed[0]["agentName"] == "Rahul Verma" and listed[0]["trackerHits"] == 3
    one = (await client.get(f"/v1/call-intel/calls/{listed[0]['id']}", headers=world.rep)).json()
    assert one["segments"][1]["speaker"] == "Customer" and one["speakerMethod"] == "estimated"
    assert one["target"] == {"kind": "lead", "id": str(lead_id)}
    assert one["summary"]["whatsapp"] == "Namaste ji, quotation bhej raha hoon."

    link = (
        await client.post(f"/v1/call-intel/calls/{one['id']}/audio-link", headers=world.rep)
    ).json()
    path = link["url"].removeprefix("/api/backend")
    played = await client.get(f"/v1{path}")
    assert played.status_code == 200 and played.content == b"ID3-call-audio"
    part = await client.get(f"/v1{path}", headers={"Range": "bytes=4-7"})
    assert part.status_code == 206 and part.content == b"call"
    assert part.headers["content-range"] == "bytes 4-7/14"
    forged = path[:-4] + ("0000" if not path.endswith("0000") else "1111")
    assert (await client.get(f"/v1{forged}")).status_code == 404

    # The follow-up becomes an approval card through the record's AI routes; not made yet.
    card = await client.post(
        f"/v1/crm/ai/records/lead/{lead_id}/task",
        headers=world.rep,
        json={"kind": "call", "title": "Send quotation", "dueAt": "2099-01-01T11:00:00+05:30"},
    )
    assert card.status_code == 200, card.text
    assert card.json()["status"] == "proposed"
    assert len(await _rows(admin_engine, "SELECT id FROM crm_activities")) == 1

    answer = await client.post(
        f"/v1/call-intel/calls/{one['id']}/ask",
        headers=world.rep,
        json={"question": "Customer ne kitna maal manga?"},
    )
    assert answer.status_code == 200 and answer.json()["mode"] == "ai"
    assert "<call>" in world.chat[-1]["messages"][1]["content"]

    page = (await client.get("/v1/call-intel/insights?days=30", headers=world.rep)).json()
    assert page["totals"]["calls"] == 1 and page["totals"]["connected"] == 1
    assert page["reps"][0]["name"] == "Rahul Verma" and page["reps"][0]["connectRate"] == 100
    assert page["trackers"][0] == {"name": "Price", "count": 2}
    assert page["weeks"][0]["calls"] == 1 and page["sentiment"]["positive"] == 1


async def test_hinglish_summaries_skips_and_honest_states(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path, key=False)
    # Off by default: nothing is downloaded.
    await world.call("off-1")
    await _work(worker)
    assert await _rows(admin_engine, "SELECT status FROM call_recordings") == [("off",)]

    # Switched on (Hinglish summaries): the call that came while it was off is picked up again;
    # without a key the audio is kept and the call says how to fix it.
    saved = await world.settings(summaryLanguage="hinglish")
    assert saved["requeued"] == 1 and saved["speech"]["ready"] is False
    assert "Groq" in saved["speech"]["message"]
    await _work(worker)
    row = (
        await _rows(admin_engine, "SELECT id, status, reason, storage_key FROM call_recordings")
    )[0]
    assert row[1] == "no_ai_key" and "Groq" in row[2] and row[3] is not None

    # A short call is skipped when only connected calls over 30 seconds are wanted.
    await world.call("short-1", seconds=12)
    await _work(worker)
    short = await _rows(admin_engine, "SELECT status, reason FROM call_recordings ORDER BY id")
    assert short[1][0] == "skipped" and "30 seconds" in short[1][1]

    # An Anthropic key has no speech-to-text: said plainly.
    await client.put(
        "/v1/ai/credentials/anthropic",
        headers=world.owner.headers,
        json={"model": "claude-haiku-4-5", "apiKey": "provider-key-5678"},
    )
    current = (await client.get("/v1/call-intel/settings", headers=world.owner.headers)).json()
    assert (
        current["speech"]["ready"] is False and "no speech-to-text" in current["speech"]["message"]
    )
    removed = await client.delete("/v1/ai/credentials/anthropic", headers=world.owner.headers)
    assert removed.status_code in (200, 204), removed.text

    # A Groq key: whisper-large-v3-turbo, and the waiting call is transcribed again on request.
    await client.put(
        "/v1/ai/credentials/groq",
        headers=world.owner.headers,
        json={"model": "llama-3.3-70b-versatile", "apiKey": "gsk_provider-key-9012"},
    )
    current = (await client.get("/v1/call-intel/settings", headers=world.owner.headers)).json()
    assert current["speech"]["model"] == "whisper-large-v3-turbo"
    again = await client.post(f"/v1/call-intel/calls/{row[0]}/retry", headers=world.rep)
    assert again.status_code == 200, again.text
    world.ai_requests.clear()
    await _work(worker)
    assert any(r.url.host == "api.groq.com" for r in world.ai_requests)
    assert "Hindi in Roman script" in json.dumps(world.chat[-1], ensure_ascii=False)
    done = await _rows(
        admin_engine, "SELECT status, summary FROM call_recordings WHERE id = :i", i=row[0]
    )
    assert done[0][0] == "done" and done[0][1]["language"] == "hinglish"

    # MyOperator gives a file name only: "provider gives no link".
    myop = await connect(client, world.owner, "myoperator")
    await client.post(
        httpx.URL(myop["callbackUrl"]).path,
        content=json.dumps(
            {
                "event_id": "m1",
                "session_id": "m1",
                "channel": "call",
                "event_type": "call.end",
                "direction": "incoming",
                "customer_identifier": "+919876500000",
                "payload": {
                    "duration": 90,
                    "legs": [{"dial_status": "ANSWER"}],
                    "recording_filename": "m1.wav",
                },
            }
        ).encode(),
        headers={"Content-Type": "application/json", "X-Janus-Token": myop["secret"]},
    )
    await _work(worker)
    linkless = await _rows(
        admin_engine, "SELECT status, reason FROM call_recordings WHERE provider = 'myoperator'"
    )
    assert linkless and linkless[0][0] == "no_link" and "MyOperator" in linkless[0][1]


async def test_who_sees_calls_isolation_erasure_and_retention(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path)
    await world.settings(keepAudioDays=30)
    await world.call("rep-call")  # the rep's (matched by phone)
    await world.call("other-call", CallFrom="09811100000", DialWhomNumber="09999999999")
    await _work(worker)
    recs = await _rows(admin_engine, "SELECT id, agent_id, status FROM call_recordings ORDER BY id")
    assert [r[2] for r in recs] == ["done", "done"] and recs[0][1] == world.rep_id
    mine, theirs = recs[0][0], recs[1][0]

    # A rep sees only their own calls, everywhere; the owner sees both.
    assert (
        await client.get(f"/v1/call-intel/calls/{theirs}", headers=world.rep)
    ).status_code == 404
    link = await client.post(f"/v1/call-intel/calls/{theirs}/audio-link", headers=world.rep)
    assert link.status_code == 404
    rep_page = (await client.get("/v1/call-intel/insights", headers=world.rep)).json()
    assert rep_page["totals"]["calls"] == 1 and rep_page["seesTeam"] is False
    boss_page = (await client.get("/v1/call-intel/insights", headers=world.owner.headers)).json()
    assert boss_page["totals"]["calls"] == 2
    only_rep = await client.get(
        f"/v1/call-intel/insights?rep={world.rep_id}", headers=world.owner.headers
    )
    assert only_rep.json()["totals"]["calls"] == 1
    assert (
        await client.get(f"/v1/call-intel/calls/{theirs}", headers=world.owner.headers)
    ).status_code == 200
    # Settings are for admins.
    assert (await client.get("/v1/call-intel/settings", headers=world.rep)).status_code == 403

    # Another company sees nothing of these calls.
    stranger = await signup(client, mailbox, "other@example.com")
    for path in (f"/v1/call-intel/calls/{mine}", f"/v1/call-intel/calls/{theirs}"):
        assert (await client.get(path, headers=stranger.headers)).status_code == 404
    assert (await client.get("/v1/call-intel/insights", headers=stranger.headers)).json()["totals"][
        "calls"
    ] == 0

    # Retention: audio older than 30 days goes, the transcript stays.
    await_key = (
        await _rows(admin_engine, "SELECT storage_key FROM call_recordings WHERE id = :i", i=theirs)
    )[0][0]
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "UPDATE call_recordings SET finished_at = now() - interval '31 days' WHERE id = :i"
            ),
            {"i": theirs},
        )
    assert await jobs.purge_audio(worker) == 1
    kept = await _rows(
        admin_engine,
        "SELECT storage_key, audio_deleted_at, segments FROM call_recordings WHERE id = :i",
        i=theirs,
    )
    assert kept[0][0] is None and kept[0][1] is not None and kept[0][2]
    assert not (tmp_path / await_key).exists()
    gone = await client.post(
        f"/v1/call-intel/calls/{theirs}/audio-link", headers=world.owner.headers
    )
    assert gone.status_code == 404 and "removed" in gone.json()["error"]["message"]

    # Erasing the rep's customer removes their recording, transcript and audio.
    contact = (
        await _rows(
            admin_engine,
            "SELECT contact_id, storage_key FROM call_recordings WHERE id = :i",
            i=mine,
        )
    )[0]
    made = await client.post(
        "/v1/privacy/requests",
        headers=world.owner.headers,
        json={
            "kind": "erasure",
            "requesterName": "Asha Rao",
            # The number the call came from, so the request matches the customer it is linked to.
            "requesterPhone": "09876543210",
            "contactId": str(contact[0]),
        },
    )
    assert made.status_code == 201, made.text
    rid = made.json()["id"]
    await client.patch(
        f"/v1/privacy/requests/{rid}", headers=world.owner.headers, json={"verified": True}
    )
    preview = await client.get(
        f"/v1/privacy/requests/{rid}/erasure-preview", headers=world.owner.headers
    )
    items = {i["key"]: i for i in preview.json()["items"]}
    assert items["call_recordings"]["count"] == 1 and items["call_recordings"]["action"] == "delete"
    done = await client.post(
        f"/v1/privacy/requests/{rid}/erase", headers=world.owner.headers, json={"confirm": "ERASE"}
    )
    assert done.status_code == 200, done.text
    assert await _rows(admin_engine, "SELECT id FROM call_recordings WHERE id = :i", i=mine) == []
    assert not (tmp_path / contact[1]).exists()
    assert len(await _rows(admin_engine, "SELECT id FROM call_recordings")) == 1


def _stereo(path: Path) -> bytes:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(8000)
        frames = b"".join(
            struct.pack("<hh", int(8000 * math.sin(i / 5)), int(8000 * math.sin(i / 9)))
            for i in range(8000 * 2)
        )
        out.writeframes(frames)
    return path.read_bytes()


@pytest.mark.skipif(speech.FFMPEG is None, reason="ffmpeg is not installed")
async def test_two_channel_recordings_know_the_speakers(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ffmpeg, ffprobe = speech.FFMPEG, speech.FFPROBE
    world = await _world(client, mailbox, admin_engine, monkeypatch, tmp_path / "store")
    monkeypatch.setattr(speech, "FFMPEG", ffmpeg)
    monkeypatch.setattr(speech, "FFPROBE", ffprobe)
    audio = _stereo(tmp_path / "call.wav")
    monkeypatch.setattr(
        intake,
        "TRANSPORT",
        httpx.MockTransport(
            lambda r: httpx.Response(200, headers={"content-type": "audio/wav"}, content=audio)
        ),
    )
    world.heard = [
        [{"start": 0.0, "end": 1.0, "text": "Hello, rate kya hai?"}],
        [{"start": 0.5, "end": 1.8, "text": "Sir, 180 rupaye metre, discount bhi."}],
    ]
    world.summary = {**world.summary, "speakers": {"S1": "customer", "S2": "agent"}}
    world.summary.pop("labels")
    await world.settings()
    await world.call("stereo")
    await _work(worker)
    row = (
        await _rows(
            admin_engine,
            "SELECT status, channels, speaker_method, segments, insights FROM call_recordings",
        )
    )[0]
    assert row[0] == "done" and row[1] == 2 and row[2] == "channels"
    assert [(s["speaker"], s["text"][:5]) for s in row[3]] == [
        ("customer", "Hello"),
        ("agent", "Sir, "),
    ]
    assert row[4]["agentQuestions"] == 0 and row[4]["customerQuestions"] == 1
    assert "S1" in world.chat[0]["messages"][1]["content"]


def test_segment_times_follow_words_and_sound_and_made_up_lines_go() -> None:
    from datetime import date

    from janus_api.ai.gateway import _segments
    from janus_api.callintel.speech import fit
    from janus_api.callintel.summary import today_words

    raw = [
        {"start": 0, "end": 16, "text": "haan ji", "no_speech_prob": 0.01, "avg_logprob": -0.2},
        {"start": 29, "end": 32, "text": "the", "no_speech_prob": 0.9, "avg_logprob": -1.2},
    ]
    words = [
        {"word": "haan", "start": 9.8, "end": 10.1},
        {"word": "ji", "start": 10.1, "end": 10.4},
    ]
    assert _segments(raw, "", 32, words) == [{"start": 9.8, "end": 10.4, "text": "haan ji"}]
    # Without word times the silent "the" still goes; the real line keeps its own times.
    assert _segments(raw, "x", 32, None) == [{"start": 0.0, "end": 16.0, "text": "haan ji"}]

    # Whisper's times run across the other side's turn on a two-channel call: cut to the sound.
    segs = [{"start": 0.0, "end": 16.0, "text": "a"}, {"start": 17.0, "end": 31.0, "text": "b"}]
    fit(segs, [(9.8, 16.4), (25.3, 30.8)])
    assert [(s["start"], s["end"]) for s in segs] == [(9.8, 16.0), (25.3, 30.8)]

    # "Friday" said on Monday 30 Nov 2026 is 4 Dec: the model is given the week spelled out.
    words_for_today = today_words(date(2026, 11, 30))
    assert (
        words_for_today.startswith("Monday 2026-11-30") and "Friday 2026-12-04" in words_for_today
    )


async def test_call_insights_count_connected_calls_as_sales_analytics_does(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    """Connected means every outcome in analytics.CONNECTED_OUTCOMES, not only "connected"; talk
    time is the logged time of those calls."""
    owner = await signup(client, mailbox)
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "insights-connected"},
        json={"name": "Meena Fabrics", "phone": "9001100231"},
    )
    assert lead.status_code in (200, 201), lead.text
    for outcome, seconds in (
        ("interested", 120),
        ("connected", 60),
        ("follow_up", 30),
        ("call_back_later", 360),
        ("no_answer", None),
    ):
        logged = await client.post(
            "/v1/activities",
            headers=owner.headers,
            json={
                "kind": "call",
                "subject": outcome,
                "leadId": lead.json()["id"],
                "contactId": lead.json()["customerId"],
                "done": True,
                "outcome": outcome,
                "durationSeconds": seconds,
            },
        )
        assert logged.status_code == 201, logged.text
    totals = (await client.get("/v1/call-intel/insights?days=7", headers=owner.headers)).json()[
        "totals"
    ]
    assert (totals["calls"], totals["connected"], totals["connectRate"]) == (5, 3, 60)
    assert totals["talkSeconds"] == 210


async def test_the_average_call_is_over_calls_with_a_length_as_on_the_rep_rows(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    lead = await client.post(
        "/v1/leads",
        headers={**owner.headers, "Idempotency-Key": "insights-average"},
        json={"name": "Meena Fabrics", "phone": "9001100232"},
    )
    assert lead.status_code in (200, 201), lead.text

    async def log(seconds: int | None) -> None:
        logged = await client.post(
            "/v1/activities",
            headers=owner.headers,
            json={
                "kind": "call",
                "subject": "Call",
                "leadId": lead.json()["id"],
                "contactId": lead.json()["customerId"],
                "done": True,
                "outcome": "connected",
                "durationSeconds": seconds,
            },
        )
        assert logged.status_code == 201, logged.text

    async def insights() -> dict[str, Any]:
        path = "/v1/call-intel/insights?days=7"
        return dict((await client.get(path, headers=owner.headers)).json())

    for _ in range(3):
        await log(None)
    page = await insights()
    # Connected calls with no length: nothing to show, not 0 min and 0:00.
    assert page["totals"]["connected"] == 3
    assert (page["totals"]["talkSeconds"], page["totals"]["averageSeconds"]) == (None, None)
    await log(300)
    page = await insights()
    assert (page["totals"]["talkSeconds"], page["totals"]["averageSeconds"]) == (300, 300)
    assert page["reps"][0]["averageSeconds"] == page["totals"]["averageSeconds"]
