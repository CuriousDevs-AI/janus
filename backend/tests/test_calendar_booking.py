"""Personal calendar sync (Google / Microsoft mocked over HTTP), the ICS feed, and booking links."""

import base64
import hashlib
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from janus_api.calendars import booking, slots, sync
from janus_api.core.config import get_settings
from janus_api.crm.reminders import run_once as remind_once
from janus_api.plugins.providers import mail_oauth
from janus_api.push import service as push
from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, signup

IST = ZoneInfo("Asia/Kolkata")
ALL_WEEK = {d: [["09:00", "18:00"]] for d in slots.DAYS}


@pytest.fixture
async def worker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(os.environ["JANUS_TEST_WORKER_URL"])
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class FakeCalendar:
    """Google Calendar and Microsoft Graph, as far as Janus uses them."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.events: dict[str, dict[str, Any]] = {}
        self.list_pages: list[httpx.Response] = []
        self.delta_pages: list[httpx.Response] = []
        self.token_forms: list[dict[str, list[str]]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token") or url.endswith("/token"):
            form = parse_qs(request.content.decode())
            self.token_forms.append(form)
            return httpx.Response(
                200, json={"access_token": "acc", "refresh_token": "ref", "expires_in": 3600}
            )
        if "openidconnect.googleapis.com" in url:
            return httpx.Response(200, json={"email": "rep@gmail.com"})
        if url.startswith("https://graph.microsoft.com/v1.0/me?"):
            return httpx.Response(200, json={"mail": "rep@contoso.com"})
        if "/calendars/primary/events" in url:
            path = request.url.path
            if request.method == "GET":
                return self.list_pages.pop(0)
            if request.method == "POST":
                body = json.loads(request.content)
                if body["id"] in self.events:
                    return httpx.Response(409, json={})
                self.events[body["id"]] = body
                return httpx.Response(200, json=body)
            event_id = path.rsplit("/", 1)[1]
            if request.method == "PATCH":
                self.events[event_id].update(json.loads(request.content))
                return httpx.Response(200, json={"id": event_id, **self.events[event_id]})
            if request.method == "DELETE":
                self.events.pop(event_id, None)
                return httpx.Response(204)
        if "calendarView/delta" in url:
            return self.delta_pages.pop(0)
        if url.startswith("https://graph.microsoft.com/v1.0/me/events"):
            if request.method == "POST":
                body = json.loads(request.content)
                self.events["ms-1"] = body
                return httpx.Response(201, json={"id": "ms-1"})
            return httpx.Response(204 if request.method == "DELETE" else 200, json={})
        return httpx.Response(404, json={})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeCalendar:
    calendar = FakeCalendar()
    monkeypatch.setattr(mail_oauth, "transport", httpx.MockTransport(calendar.handler))
    settings = get_settings()
    monkeypatch.setattr(settings, "google_client_id", "google-client")
    monkeypatch.setattr(settings, "google_client_secret", SecretStr("google-secret"))
    monkeypatch.setattr(settings, "google_calendar_approved", True)
    monkeypatch.setattr(settings, "microsoft_client_id", "ms-client")
    monkeypatch.setattr(settings, "microsoft_client_secret", SecretStr("ms-secret"))
    return calendar


async def _connect(
    client: httpx.AsyncClient, who: Account | dict[str, str], provider: str = "google"
) -> str:
    headers = who if isinstance(who, dict) else who.headers
    started = await client.post(f"/v1/me/calendar/connect/{provider}", headers=headers)
    assert started.status_code == 200, started.text
    state = parse_qs(urlsplit(started.json()["url"]).query)["state"][0]
    done = await client.post(
        f"/v1/me/calendar/oauth/{provider}/finish",
        headers=headers,
        json={"code": "the-code", "state": state},
    )
    assert done.status_code == 200, done.text
    return state


async def _lead(
    client: httpx.AsyncClient, who: Account, phone: str = "9876500001"
) -> dict[str, Any]:
    made = await client.post(
        "/v1/leads",
        headers={**who.headers, "Idempotency-Key": f"lead-{phone}"},
        json={"name": "Asha Traders", "phone": phone},
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


def _day(ahead: int) -> date:
    return datetime.now(IST).date() + timedelta(days=ahead)


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=IST)


# ── Slots (pure) ─────────────────────────────────────────────────────────────────────────────


def test_slots_follow_hours_buffers_notice_and_busy() -> None:
    day = date(2026, 12, 7)  # a Monday
    rules = slots.Rules(
        timezone="Asia/Kolkata",
        working_hours={"mon": [["10:00", "12:00"]], "tue": []},
        duration=30,
        buffer_before=0,
        buffer_after=15,
        min_notice_minutes=60,
        max_days_ahead=10,
    )
    now = _at(day, 9, 30)
    busy = [(_at(day, 11, 0), _at(day, 11, 30))]
    found = [s.strftime("%H:%M") for s in slots.open_slots(rules, now, day, 2, busy)]
    # 10:30 is the earliest (an hour's notice); 10:30+30+15 buffer touches 11:00, so it goes too;
    # nothing until 11:30; the last start leaves 30 minutes before 12:00. Tuesday is closed.
    assert found == ["11:30"]
    later = slots.open_slots(rules, _at(day, 6, 0), day, 1, [])
    assert [s.strftime("%H:%M") for s in later] == [
        "10:00",
        "10:15",
        "10:30",
        "10:45",
        "11:00",
        "11:15",
        "11:30",
    ]
    # Beyond max_days_ahead nothing is offered.
    assert slots.open_slots(rules, now, day + timedelta(days=14), 1, []) == []
    with pytest.raises(ValueError):
        slots.valid_hours({"mon": [["12:00", "10:00"]]})


# ── Calendar connection ──────────────────────────────────────────────────────────────────────


async def test_without_platform_settings_the_calendar_says_it_is_waiting(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    status = (await client.get("/v1/me/calendar", headers=owner.headers)).json()
    assert all(not p["available"] and "Waiting for" in p["waiting"] for p in status["providers"])
    refused = await client.post("/v1/me/calendar/connect/google", headers=owner.headers)
    assert refused.status_code == 409 and "Waiting for Google" in refused.json()["error"]["message"]


async def test_oauth_uses_signed_state_and_pkce(
    client: httpx.AsyncClient, mailbox: Mailbox, fake: FakeCalendar
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    started = await client.post("/v1/me/calendar/connect/google", headers=owner.headers)
    query = parse_qs(urlsplit(started.json()["url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["openid email https://www.googleapis.com/auth/calendar.events.owned"]
    state = query["state"][0]
    # Someone else cannot finish this person's sign-in, nor can a mailbox state be replayed.
    other = await client.post(
        "/v1/me/calendar/oauth/google/finish", headers=rep, json={"code": "c", "state": state}
    )
    assert other.status_code == 400
    mailbox_state = mail_oauth.make_state(owner.tenant_id, owner.user_id, "gmail")
    replay = await client.post(
        "/v1/me/calendar/oauth/google/finish",
        headers=owner.headers,
        json={"code": "c", "state": mailbox_state},
    )
    assert replay.status_code == 400
    done = await client.post(
        "/v1/me/calendar/oauth/google/finish",
        headers=owner.headers,
        json={"code": "c", "state": state},
    )
    assert done.status_code == 200, done.text
    verifier = fake.token_forms[-1]["code_verifier"][0]
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    assert expected.decode() == query["code_challenge"][0]
    connection = done.json()["connection"]
    assert connection["accountEmail"] == "rep@gmail.com" and connection["status"] == "connected"
    # The rep sees only their own (empty) calendar.
    assert (await client.get("/v1/me/calendar", headers=rep)).json()["connection"] is None


async def test_meetings_are_created_moved_and_removed_in_the_calendar(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    fake: FakeCalendar,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    await _connect(client, owner)
    lead = await _lead(client, owner)
    due = _at(_day(2), 11)
    made = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "meeting",
            "subject": "Plant visit",
            "contactId": lead["customerId"],
            "leadId": lead["id"],
            "dueAt": due.isoformat(),
            "durationSeconds": 3600,
        },
    )
    assert made.status_code == 201, made.text
    activity_id = int(made.json()["id"])
    # A to-do without a time is not pushed.
    await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={"kind": "task", "subject": "Send brochure"},
    )
    assert await sync.push_once(worker)
    key = f"janus{owner.tenant_id}a{activity_id}c"
    [(event_id, event)] = list(fake.events.items())
    assert event_id.startswith(key)
    assert event["summary"].startswith("Meeting: Plant visit")
    assert f"/leads/{lead['id']}" in event["description"]
    assert event["extendedProperties"]["private"]["janusActivity"] == str(activity_id)
    assert datetime.fromisoformat(event["end"]["dateTime"]) - due == timedelta(hours=1)

    moved = await client.post(
        f"/v1/activities/{activity_id}/reschedule",
        headers=owner.headers,
        json={"dueAt": (due + timedelta(days=1)).isoformat()},
    )
    assert moved.status_code == 200, moved.text
    assert await sync.push_once(worker)
    assert [c.method for c in fake.calls[-1:]] == ["PATCH"]
    assert datetime.fromisoformat(fake.events[event_id]["start"]["dateTime"]) == due + timedelta(
        days=1
    )
    # Nothing changed: nothing is sent.
    calls = len(fake.calls)
    async with admin_engine.begin() as db:
        await db.execute(
            text("INSERT INTO calendar_jobs (tenant_id, activity_id) VALUES (:t, :a)"),
            {"t": owner.tenant_id, "a": activity_id},
        )
    assert await sync.push_once(worker)
    assert len(fake.calls) == calls

    gone = await client.delete(f"/v1/activities/{activity_id}", headers=owner.headers)
    assert gone.status_code == 204
    assert await sync.push_once(worker)
    assert fake.events == {}
    async with admin_engine.connect() as db:
        links = await db.scalar(text("SELECT count(*) FROM calendar_event_links"))
        jobs = await db.scalar(text("SELECT count(*) FROM calendar_jobs"))
    assert links == 0 and jobs == 0
    assert not await sync.push_once(worker)


async def test_a_withdrawn_sign_in_asks_to_reconnect(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    fake: FakeCalendar,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    await _connect(client, owner)
    async with admin_engine.begin() as db:
        await db.execute(text("UPDATE calendar_connections SET access_expires_at = now()"))

    def refused(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(400, json={"error": "invalid_grant"})
        return fake.handler(request)

    mail_oauth.transport = httpx.MockTransport(refused)
    assert await sync.sync_once(worker)
    status = (await client.get("/v1/me/calendar", headers=owner.headers)).json()
    assert status["connection"]["status"] == "reconnect"
    assert "sign in again" in status["connection"]["lastError"]
    # A calendar that needs a new sign-in is not read again until it gets one.
    assert not await sync.sync_once(worker)


async def test_google_busy_times_sync_incrementally_and_restart_on_410(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    fake: FakeCalendar,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    await _connect(client, owner)
    start = _at(_day(2), 10)
    one = {
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": (start + timedelta(hours=1)).isoformat()},
    }
    fake.list_pages = [
        httpx.Response(200, json={"items": [{"id": "e1", **one}], "nextPageToken": "p2"}),
        httpx.Response(
            200,
            json={
                "items": [{"id": "e2", **one, "transparency": "transparent"}],
                "nextSyncToken": "sync-1",
            },
        ),
    ]
    assert await sync.sync_once(worker)
    first = [r for r in fake.calls if r.method == "GET" and "/events" in str(r.url)]
    assert "timeMin" in first[0].url.params and first[1].url.params["pageToken"] == "p2"

    async def busy() -> list[str]:
        async with admin_engine.connect() as db:
            rows = await db.scalars(text("SELECT external_id FROM calendar_busy ORDER BY 1"))
            return list(rows)

    assert await busy() == ["e1"]
    # Not due again for five minutes; "sync now" makes it due.
    assert not await sync.sync_once(worker)
    await client.post("/v1/me/calendar/sync", headers=owner.headers)
    fake.list_pages = [
        httpx.Response(
            200,
            json={
                "items": [{"id": "e1", "status": "cancelled"}, {"id": "e3", **one}],
                "nextSyncToken": "sync-2",
            },
        )
    ]
    assert await sync.sync_once(worker)
    last = fake.calls[-1]
    assert last.url.params["syncToken"] == "sync-1" and "timeMin" not in last.url.params
    assert await busy() == ["e3"]

    await client.post("/v1/me/calendar/sync", headers=owner.headers)
    fake.list_pages = [
        httpx.Response(410, json={}),
        httpx.Response(200, json={"items": [{"id": "e4", **one}], "nextSyncToken": "sync-3"}),
    ]
    assert await sync.sync_once(worker)
    assert await busy() == ["e4"]
    async with admin_engine.connect() as db:
        cursor = await db.scalar(text("SELECT sync_cursor FROM calendar_connections"))
    assert cursor == "sync-3"


async def test_microsoft_delta_sync_and_event_push(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    fake: FakeCalendar,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
) -> None:
    owner = await signup(client, mailbox)
    await _connect(client, owner, "microsoft")
    start = _at(_day(3), 15).astimezone(UTC).replace(tzinfo=None)
    item = {
        "id": "m1",
        "showAs": "busy",
        "start": {"dateTime": start.isoformat() + ".0000000", "timeZone": "UTC"},
        "end": {"dateTime": (start + timedelta(minutes=45)).isoformat(), "timeZone": "UTC"},
    }
    fake.delta_pages = [
        httpx.Response(
            200,
            json={
                "value": [
                    item,
                    {"id": "m2", **{k: v for k, v in item.items() if k != "id"}, "showAs": "free"},
                ],
                "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/calendarView/delta?$skiptoken=s1",
            },
        ),
        httpx.Response(
            200,
            json={
                "value": [],
                "@odata.deltaLink": "https://graph.microsoft.com/v1.0/me/calendarView/delta?$deltatoken=d1",
            },
        ),
    ]
    assert await sync.sync_once(worker)
    async with admin_engine.connect() as db:
        rows = (
            await db.execute(text("SELECT external_id, ends_at - starts_at FROM calendar_busy"))
        ).all()
        cursor = await db.scalar(text("SELECT sync_cursor FROM calendar_connections"))
    assert [(r[0], r[1]) for r in rows] == [("m1", timedelta(minutes=45))]
    assert cursor.endswith("$deltatoken=d1")
    await client.post("/v1/me/calendar/sync", headers=owner.headers)
    fake.delta_pages = [
        httpx.Response(
            200,
            json={
                "value": [{"id": "m1", "@removed": {"reason": "deleted"}}],
                "@odata.deltaLink": cursor,
            },
        )
    ]
    assert await sync.sync_once(worker)
    assert str(fake.calls[-1].url).endswith("$deltatoken=d1")
    async with admin_engine.connect() as db:
        assert await db.scalar(text("SELECT count(*) FROM calendar_busy")) == 0

    lead = await _lead(client, owner)
    made = await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "call",
            "subject": "Follow-up call",
            "contactId": lead["customerId"],
            "dueAt": _at(_day(2), 12).isoformat(),
        },
    )
    assert made.status_code == 201
    assert await sync.push_once(worker)
    body = fake.events["ms-1"]
    assert body["transactionId"].startswith(f"janus{owner.tenant_id}a")
    assert body["subject"].startswith("Call: Follow-up call") and body["start"]["timeZone"] == "UTC"


# ── ICS feed ─────────────────────────────────────────────────────────────────────────────────


async def test_ics_feed_lists_my_tasks_and_can_be_revoked(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    lead = await _lead(client, owner)
    await client.post(
        "/v1/activities",
        headers=owner.headers,
        json={
            "kind": "meeting",
            "subject": "Demo, with samples; bring catalogue",
            "contactId": lead["customerId"],
            "dueAt": _at(_day(1), 16, 30).isoformat(),
        },
    )
    made = (await client.post("/v1/me/calendar/feed", headers=owner.headers)).json()
    token = made["url"].rsplit("/", 1)[1]
    assert made["url"].endswith(".ics")
    feed = await client.get(f"/v1/public/calendar-feed/{token}")
    assert feed.status_code == 200 and feed.headers["content-type"].startswith("text/calendar")
    body = feed.text
    assert (
        body.startswith("BEGIN:VCALENDAR\r\n")
        and "SUMMARY:Meeting: Demo\\, with samples\\;" in body
    )
    assert f"/customers/{lead['customerId']}" in body.replace("\r\n ", "")
    # The rep's own feed does not carry the owner's meetings.
    rep_made = (await client.post("/v1/me/calendar/feed", headers=rep)).json()
    rep_feed = await client.get(f"/v1/public/calendar-feed/{rep_made['url'].rsplit('/', 1)[1]}")
    assert "BEGIN:VEVENT" not in rep_feed.text
    # Tampered or revoked links stop working; a new link replaces the old one.
    assert (await client.get(f"/v1/public/calendar-feed/x{token}")).status_code == 404
    again = (await client.post("/v1/me/calendar/feed", headers=owner.headers)).json()
    assert (await client.get(f"/v1/public/calendar-feed/{token}")).status_code == 404
    await client.delete("/v1/me/calendar/feed", headers=owner.headers)
    new_token = again["url"].rsplit("/", 1)[1]
    assert (await client.get(f"/v1/public/calendar-feed/{new_token}")).status_code == 404


async def test_feed_calendar_and_reminders_read_as_their_person_reads_the_task(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    fake: FakeCalendar,
    worker: async_sessionmaker[AsyncSession],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A feed, a synced event and a reminder are made outside the person's request; each reads
    their task as their own screens do, and a change of their role's rules reaches the event."""
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    await _connect(client, rep)
    lead = await client.post(
        "/v1/leads",
        headers={**rep, "Idempotency-Key": "lead-rep"},
        json={"name": "Kavya Textiles", "phone": "9876500002"},
    )
    assert lead.status_code == 201, lead.text
    due = _at(_day(1), 11)
    made = await client.post(
        "/v1/activities",
        headers=rep,
        json={
            "kind": "meeting",
            "subject": "Collect PO and advance (₹2,40,000)",
            "description": "Ring 98765 00002 first",
            "contactId": lead.json()["customerId"],
            "dueAt": due.isoformat(),
            "remindAt": (due - timedelta(hours=1)).isoformat(),
        },
    )
    assert made.status_code == 201, made.text
    activity_id = int(made.json()["id"])
    assert await sync.push_once(worker)
    [(event_id, event)] = list(fake.events.items())
    assert "₹2,40,000" in event["summary"] and "+919876500002" in event["description"]

    roles = (await client.get("/v1/field-access", headers=owner.headers)).json()["roles"]
    agent = next(r["id"] for r in roles if r["name"] == "agent")
    hidden = {"amount": "hidden", "phone": "hidden", "owner": "hidden"}
    changed = await client.put(
        f"/v1/field-access/{agent}", headers=owner.headers, json={"fields": hidden}
    )
    assert changed.status_code == 200, changed.text
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "UPDATE crm_activities SET owner_hidden_text = :t,"
                " remind_at = now() - interval '1 minute' WHERE id = :i"
            ),
            {
                "t": json.dumps({"subject": "Collect PO for (owner hidden) (₹2,40,000)"}),
                "i": activity_id,
            },
        )
    shown = (await client.get(f"/v1/activities/{activity_id}", headers=rep)).json()
    assert shown["subject"] == "Collect PO for (owner hidden) (₹ (hidden))"

    # The rule change alone rewrites the event already in their calendar.
    assert await sync.push_once(worker)
    event = fake.events[event_id]
    assert event["summary"] == f"Meeting: {shown['subject']} – Kavya Textiles"
    assert "98765" not in event["description"] and "+91" not in event["description"]
    assert "Ring (phone hidden) first" in event["description"]
    assert "\nCustomer: Kavya Textiles\nOpen in Janus" in event["description"]

    made_feed = (await client.post("/v1/me/calendar/feed", headers=rep)).json()
    feed = await client.get(f"/v1/public/calendar-feed/{made_feed['url'].rsplit('/', 1)[1]}")
    body = feed.text.replace("\r\n ", "")
    assert "SUMMARY:Meeting: Collect PO for (owner hidden) (₹ (hidden)) – Kavya Textiles" in body
    assert "2\\,40\\,000" not in body and "98765" not in body

    sent: list[dict[str, str]] = []

    async def browsers(_db: AsyncSession, _user: int, _t: list[int], m: dict[str, str]) -> int:
        sent.append(m)
        return 1

    monkeypatch.setattr(push, "send_to_user", browsers)
    assert await remind_once(worker)
    assert sent[0]["body"] == f"{shown['subject']} · Kavya Textiles"


# ── Booking links ────────────────────────────────────────────────────────────────────────────


async def _page(client: httpx.AsyncClient, who: Account, **extra: Any) -> dict[str, Any]:
    made = await client.post(
        "/v1/booking-pages",
        headers=who.headers,
        json={
            "title": "Product demo",
            "durations": [30, 60],
            "workingHours": ALL_WEEK,
            "minNoticeMinutes": 0,
            "bufferAfter": 15,
            "questions": {"email": "optional", "requirement": "required"},
            **extra,
        },
    )
    assert made.status_code == 201, made.text
    return dict(made.json())


def _form(start: datetime, **extra: Any) -> dict[str, Any]:
    return {
        "start": start.isoformat(),
        "duration": 30,
        "name": "Ravi Kumar",
        "phone": "98765 43210",
        "email": "ravi@example.com",
        "requirement": "Need 200 units",
        "elapsedMs": 8000,
        **extra,
    }


async def test_booking_creates_lead_meeting_notification_and_confirmation(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rep = await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    page = await _page(client, owner)
    slug = page["slug"]
    assert page["url"].endswith(f"/b/{slug}")
    public = await client.get(f"/v1/public/booking/{slug}")
    assert public.status_code == 200 and public.json()["host"] == "Owner"
    day = _day(2)
    found = (await client.get(f"/v1/public/booking/{slug}/slots?from={day}&days=1")).json()
    starts = [datetime.fromisoformat(s) for s in found["days"][0]["slots"]]
    assert starts[0] == _at(day, 9) and starts[-1] == _at(day, 17, 30)

    booked = await client.post(f"/v1/public/booking/{slug}/book", json=_form(_at(day, 10)))
    assert booked.status_code == 201, booked.text
    manage_link = booked.json()["manageUrl"]
    token = manage_link.rsplit("/", 1)[1]

    leads = (await client.get("/v1/leads", headers=owner.headers)).json()
    assert len(leads) == 1 and leads[0]["source"] == "booking_link"
    assert leads[0]["phone"] == "+919876543210" and leads[0]["ownerName"] == "Owner"
    meetings = (await client.get("/v1/activities", headers=owner.headers)).json()
    items = meetings["items"] if isinstance(meetings, dict) else meetings
    [meeting] = [a for a in items if a["kind"] == "meeting"]
    assert datetime.fromisoformat(meeting["dueAt"]) == _at(day, 10)
    # The customer's email: when, where, and the link to change it.
    [(to, subject, body)] = [m for m in mailbox.messages if m[0] == "ravi@example.com"]
    assert subject.startswith("Booked: Product demo") and manage_link in body and "IST" in body
    # The 10:00 slot and its 15-minute buffer are gone; 10:45 is the next.
    after = (await client.get(f"/v1/public/booking/{slug}/slots?from={day}&days=1")).json()
    times = [datetime.fromisoformat(s) for s in after["days"][0]["slots"]]
    assert _at(day, 10) not in times and _at(day, 9, 30) not in times and _at(day, 10, 45) in times
    # A second booking by the same phone joins the same customer and open lead.
    again = await client.post(f"/v1/public/booking/{slug}/book", json=_form(_at(day, 14), email=""))
    assert again.status_code == 201, again.text
    assert len((await client.get("/v1/leads", headers=owner.headers)).json()) == 1
    async with admin_engine.connect() as db:
        rows = (await db.execute(text("SELECT lead_id, contact_id FROM bookings"))).all()
        kinds = list(await db.scalars(text("SELECT kind FROM notification_events ORDER BY id")))
    assert len({r.lead_id for r in rows}) == 1 and len({r.contact_id for r in rows}) == 1
    assert "booking" in kinds
    # The same time cannot be booked twice.
    twice = await client.post(f"/v1/public/booking/{slug}/book", json=_form(_at(day, 14)))
    assert twice.status_code == 409

    # Reschedule and cancel through the signed link.
    seen = (await client.get(f"/v1/public/booking/manage/{token}")).json()
    assert seen["status"] == "confirmed" and seen["canChange"]
    moved = await client.post(
        f"/v1/public/booking/manage/{token}/reschedule", json={"start": _at(day, 16).isoformat()}
    )
    assert moved.status_code == 200, moved.text
    async with admin_engine.connect() as db:
        due = await db.scalar(
            text(
                "SELECT due_at FROM crm_activities"
                " WHERE source_key LIKE 'booking:%' ORDER BY id LIMIT 1"
            )
        )
    assert due == _at(day, 16)
    forged = token[:-1] + ("a" if token[-1] != "a" else "b")
    assert (await client.get(f"/v1/public/booking/manage/{forged}")).status_code == 404
    cancelled = await client.post(
        f"/v1/public/booking/manage/{token}/cancel", json={"reason": "Travel"}
    )
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    async with admin_engine.connect() as db:
        deleted = await db.scalar(
            text(
                "SELECT deleted_at IS NOT NULL FROM crm_activities"
                " WHERE source_key LIKE 'booking:%' ORDER BY id LIMIT 1"
            )
        )
    assert deleted
    assert (
        await client.post(
            f"/v1/public/booking/manage/{token}/reschedule",
            json={"start": _at(day, 17).isoformat()},
        )
    ).status_code == 409
    # The rep cannot change the owner's page; a page for a team needs a manager.
    assert (
        await client.patch(
            f"/v1/booking-pages/{page['id']}", headers=rep, json={"title": "Mine now"}
        )
    ).status_code == 403
    team = await client.post(
        "/v1/booking-pages",
        headers=rep,
        json={"title": "Team demo", "teamMemberIds": [str(owner.user_id)]},
    )
    assert team.status_code == 403


async def test_round_robin_gives_each_booking_to_the_next_free_person(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await accept_new(client, await invite(client, mailbox, owner, "rep@example.com"))
    async with admin_engine.connect() as db:
        rep_id = await db.scalar(text("SELECT id FROM users WHERE email = 'rep@example.com'"))
    page = await _page(client, owner, teamMemberIds=[str(owner.user_id), str(rep_id)])
    day = _day(3)
    for i, hour in enumerate((10, 10, 11)):
        made = await client.post(
            f"/v1/public/booking/{page['slug']}/book",
            json=_form(_at(day, hour), phone=f"98765000{i:02d}", email=f"c{i}@example.com"),
        )
        assert made.status_code == 201, made.text
    async with admin_engine.connect() as db:
        people = list(await db.scalars(text("SELECT assigned_to FROM bookings ORDER BY id")))
    # Turns alternate, and two people can take the same 10:00 slot.
    assert people[0] != people[1] and set(people) == {owner.user_id, rep_id}
    third = await client.post(
        f"/v1/public/booking/{page['slug']}/book",
        json=_form(_at(day, 10), phone="9876500099", email="late@example.com"),
    )
    assert third.status_code == 409


async def test_calendar_busy_times_close_slots(
    client: httpx.AsyncClient, mailbox: Mailbox, fake: FakeCalendar, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    await _connect(client, owner)
    page = await _page(client, owner)
    day = _day(2)
    async with admin_engine.begin() as db:
        await db.execute(
            text(
                "INSERT INTO calendar_busy"
                " (tenant_id, connection_id, external_id, starts_at, ends_at)"
                " SELECT tenant_id, id, 'x', :s, :e FROM calendar_connections"
            ),
            {"s": _at(day, 12), "e": _at(day, 13)},
        )
    found = (await client.get(f"/v1/public/booking/{page['slug']}/slots?from={day}&days=1")).json()
    times = [datetime.fromisoformat(s) for s in found["days"][0]["slots"]]
    assert _at(day, 11, 30) not in times and _at(day, 12) not in times
    assert _at(day, 13) in times and _at(day, 11) in times


async def test_public_form_refuses_robots_and_limits_tries(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    page = await _page(client, owner)
    url = f"/v1/public/booking/{page['slug']}/book"
    day = _day(4)
    robot = await client.post(url, json=_form(_at(day, 10), website="http://spam.example"))
    assert robot.status_code == 422
    hasty = await client.post(url, json=_form(_at(day, 10), elapsedMs=300))
    assert hasty.status_code == 422
    missing = await client.post(url, json=_form(_at(day, 10), requirement=""))
    assert missing.status_code == 422
    closed = await client.post(url, json=_form(_at(day, 20)))
    assert closed.status_code == 409
    fifth = await client.post(url, json=_form(_at(day, 11), phone="9876511111"))
    assert fifth.status_code == 201
    limited = await client.post(url, json=_form(_at(day, 12), phone="9876522222"))
    assert limited.status_code == 429
    assert (await client.get("/v1/public/booking/no-such-page")).status_code == 404
    monkeypatch.setattr(booking, "READS_PER_PAGE_HOUR", 1)
    await client.get(f"/v1/public/booking/{page['slug']}")
    assert (await client.get(f"/v1/public/booking/{page['slug']}")).status_code == 429


async def test_booking_pages_stay_inside_their_company(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    page = await _page(client, owner)
    other = await signup(client, mailbox, "other@example.com")
    assert (
        await client.get(f"/v1/booking-pages/{page['id']}", headers=other.headers)
    ).status_code == 404
    assert (
        await client.patch(
            f"/v1/booking-pages/{page['id']}", headers=other.headers, json={"title": "Taken"}
        )
    ).status_code == 404
    assert (await client.get("/v1/booking-pages", headers=other.headers)).json() == []
    taken = await client.post(
        "/v1/booking-pages", headers=other.headers, json={"title": "Demo", "slug": page["slug"]}
    )
    assert taken.status_code == 409
    # Booking on the first company's page lands in the first company only.
    made = await client.post(
        f"/v1/public/booking/{page['slug']}/book", json=_form(_at(_day(2), 10))
    )
    assert made.status_code == 201
    assert (await client.get("/v1/leads", headers=other.headers)).json() == []
    assert len((await client.get("/v1/leads", headers=owner.headers)).json()) == 1
