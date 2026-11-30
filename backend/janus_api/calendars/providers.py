"""Google Calendar and Outlook / Microsoft 365 calendars over HTTP, for one signed-in person.

Sign-in (both): OAuth 2.0 authorization code flow with a signed `state` (CSRF) and PKCE S256, the
same plumbing as the mailboxes (plugins/providers/mail_oauth.py), under their own provider names
("google_calendar", "microsoft_calendar") so a mailbox sign-in can never be replayed here.
https://developers.google.com/identity/protocols/oauth2/web-server
https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow

Google scopes, the least that works: openid email (who signed in) and calendar.events.owned
("create, read, change and delete events on calendars you own"), which events.insert, patch,
delete and events.list all accept. Busy times come from listing the primary calendar's events, so
no free/busy scope is needed. calendar.events.owned is a sensitive scope: a public app needs
Google's verification, so Google stays "waiting for approval" until JANUS_GOOGLE_CALENDAR_APPROVED.
https://developers.google.com/workspace/calendar/api/auth
https://developers.google.com/workspace/calendar/api/v3/reference/events/insert
https://developers.google.com/workspace/calendar/api/v3/reference/events/list

Google reading: events.list on "primary" with singleEvents=true. The first (full) sync starts a
day back (timeMin); later ones send only the stored nextSyncToken (timeMin is not allowed with
it) and get changes, deleted events included (status "cancelled"). 410 Gone: forget the token
and the busy times, sync in full again. transparency "transparent" means the time is free.
https://developers.google.com/workspace/calendar/api/guides/sync

Google writing: events.insert with a client-chosen id (base32hex: a-v and 0-9, 5-1024 chars),
derived from the company, activity and connection, so a retry after a lost answer cannot make a
second event; when the id already exists (409) the event is patched instead.

Microsoft scopes: openid profile email offline_access User.Read Calendars.ReadWrite (the least
privileged permission for POST /me/events; it also covers calendarView delta).
https://learn.microsoft.com/en-us/graph/api/user-post-events?view=graph-rest-1.0
Microsoft reading: GET /me/calendarView/delta?startDateTime&endDateTime on the primary calendar,
following @odata.nextLink until @odata.deltaLink, whose whole URL is the cursor. Deleted events
come back under "@removed"; showAs "free" is not busy. The window is fixed when the round starts,
so Janus starts a new round when it gets close to its end.
https://learn.microsoft.com/en-us/graph/api/event-delta?view=graph-rest-1.0
Microsoft writing: POST /me/events with a transactionId (Graph ignores a repeated create with the
same one), PATCH /me/events/{id}, DELETE /me/events/{id}. Throttling: 429 with Retry-After.
https://learn.microsoft.com/en-us/graph/throttling-limits
"""

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.plugins.providers import mail_oauth
from janus_api.plugins.providers.mail_oauth import RetryLater, SignInExpired, Tokens

PROVIDERS = ("google", "microsoft")
NAMES = {"google": "Google Calendar", "microsoft": "Outlook / Microsoft 365"}
STATE_NAMES = {"google": "google_calendar", "microsoft": "microsoft_calendar"}

GOOGLE_SCOPES = "openid email https://www.googleapis.com/auth/calendar.events.owned"
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE = "https://oauth2.googleapis.com/revoke"
GOOGLE_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
GOOGLE_EVENTS = "https://www.googleapis.com/calendar/v3/calendars/primary/events"

MS_SCOPES = "openid profile email offline_access User.Read Calendars.ReadWrite"
GRAPH = "https://graph.microsoft.com/v1.0"

MAX_PAGES = 40
WINDOW_BACK = timedelta(days=1)
WINDOW_AHEAD = timedelta(days=120)


class CursorGone(Exception):
    """The provider no longer knows the sync cursor: start a full sync."""


@dataclass(frozen=True)
class EventData:
    key: str
    summary: str
    description: str
    location: str
    start: datetime
    end: datetime
    all_day: bool
    timezone: str
    activity_id: int


@dataclass(frozen=True)
class Change:
    external_id: str
    starts_at: datetime | None = None  # None: removed, cancelled or free
    ends_at: datetime | None = None


@dataclass(frozen=True)
class Pulled:
    changes: list[Change]
    cursor: str
    window_end: datetime | None


def event_key(tenant_id: int, activity_id: int, connection_id: int) -> str:
    """A stable event id that Google accepts (base32hex) and Microsoft takes as transactionId."""
    return f"janus{tenant_id}a{activity_id}c{connection_id}"


def configured(provider: str) -> str | None:
    """None when the sign-in can start; otherwise the honest reason it cannot yet."""
    settings = get_settings()
    if provider == "google":
        if not (settings.google_client_id and settings.google_client_secret.get_secret_value()):
            return (
                "Waiting for Google approval: Janus's Google app is not set up on this server yet."
                " Use the calendar feed below meanwhile."
            )
        if not settings.google_calendar_approved:
            return (
                "Waiting for Google approval: Google has to verify Janus before people outside the"
                " test list can connect their calendar. Use the calendar feed below meanwhile."
            )
        return None
    if provider == "microsoft":
        if settings.microsoft_client_id and settings.microsoft_client_secret.get_secret_value():
            return None
        return (
            "Waiting for Microsoft approval: Janus's Microsoft app is not set up on this server"
            " yet. Use the calendar feed below meanwhile."
        )
    raise ApiError("not_found", "Unknown calendar provider.", 404)


def redirect_uri(provider: str) -> str:
    """Register exactly this address in the Google / Microsoft app."""
    return f"{get_settings().frontend_url.rstrip('/')}/account/calendar/oauth/{provider}"


def _ms_login() -> str:
    return f"https://login.microsoftonline.com/{get_settings().microsoft_tenant}/oauth2/v2.0"


def authorize_url(provider: str, state: str) -> str:
    settings = get_settings()
    common = {
        "response_type": "code",
        "redirect_uri": redirect_uri(provider),
        "state": state,
        "code_challenge": mail_oauth.challenge(state),
        "code_challenge_method": "S256",
    }
    if provider == "google":
        params = {
            **common,
            "client_id": settings.google_client_id,
            "scope": GOOGLE_SCOPES,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        }
        return f"{GOOGLE_AUTH}?{urlencode(params)}"
    params = {
        **common,
        "client_id": settings.microsoft_client_id,
        "response_mode": "query",
        "scope": MS_SCOPES,
        "prompt": "select_account",
    }
    return f"{_ms_login()}/authorize?{urlencode(params)}"


async def _token(provider: str, form: dict[str, str]) -> Tokens:
    settings = get_settings()
    if provider == "google":
        url = GOOGLE_TOKEN
        form = {
            **form,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret.get_secret_value(),
        }
    else:
        url = f"{_ms_login()}/token"
        form = {
            **form,
            "client_id": settings.microsoft_client_id,
            "client_secret": settings.microsoft_client_secret.get_secret_value(),
            "scope": MS_SCOPES,
        }
    async with mail_oauth.client() as http:
        try:
            response = await http.post(url, data=form)
        except httpx.HTTPError as error:
            raise ApiError(
                "provider_unreachable", f"{NAMES[provider]} sign-in could not be reached.", 502
            ) from error
    body: dict[str, Any] = response.json() if response.content else {}
    if response.status_code != 200:
        if body.get("error") in {"invalid_grant", "interaction_required", "consent_required"}:
            raise SignInExpired(NAMES[provider])
        raise ApiError(
            "oauth_failed", f"{NAMES[provider]} did not accept the sign-in. Try again.", 422
        )
    return Tokens(
        access_token=str(body.get("access_token", "")),
        refresh_token=str(body.get("refresh_token", "")),
        expires_in=int(body.get("expires_in", 3600)),
    )


async def exchange(provider: str, code: str, state: str) -> Tokens:
    return await _token(
        provider,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(provider),
            "code_verifier": mail_oauth.verifier(state),
        },
    )


async def refresh(provider: str, refresh_token: str) -> Tokens:
    tokens = await _token(provider, {"grant_type": "refresh_token", "refresh_token": refresh_token})
    if not tokens.refresh_token:  # Google keeps the old one; Microsoft sends a new one each time.
        tokens = Tokens(tokens.access_token, refresh_token, tokens.expires_in)
    return tokens


async def revoke(provider: str, refresh_token: str) -> None:
    """Google can withdraw the grant; Microsoft cannot per app (people remove Janus in My Apps)."""
    if provider != "google" or not refresh_token:
        return
    async with mail_oauth.client(timeout=10) as http:
        try:
            await http.post(GOOGLE_REVOKE, data={"token": refresh_token})
        except httpx.HTTPError:
            pass


async def _call(
    provider: str,
    access: str,
    method: str,
    url: str,
    *,
    json: dict[str, Any] | None = None,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    async with mail_oauth.client() as http:
        try:
            response = await http.request(
                method,
                url,
                json=json,
                params=params,
                headers={"Authorization": f"Bearer {access}", **(headers or {})},
            )
        except httpx.HTTPError as error:
            raise ApiError(
                "provider_unreachable", f"{NAMES[provider]} did not answer.", 502
            ) from error
    if response.status_code == 401:
        raise SignInExpired(NAMES[provider])
    if response.status_code == 429 or (
        response.status_code == 403 and b"ateLimitExceeded" in response.content
    ):
        raise RetryLater(mail_oauth.retry_after(response))
    return response


def _fail(provider: str, response: httpx.Response) -> ApiError:
    return ApiError(
        "calendar_failed",
        f"{NAMES[provider]} refused the change ({response.status_code}).",
        502,
    )


async def whoami(provider: str, access: str) -> str:
    if provider == "google":
        response = await _call(provider, access, "GET", GOOGLE_USERINFO)
        body = response.json() if response.status_code == 200 else {}
        return str(body.get("email") or "")[:320]
    response = await _call(provider, access, "GET", f"{GRAPH}/me?$select=mail,userPrincipalName")
    body = response.json() if response.status_code == 200 else {}
    return str(body.get("mail") or body.get("userPrincipalName") or "")[:320]


# ── Writing ──────────────────────────────────────────────────────────────────────────────────


def _google_body(event: EventData) -> dict[str, Any]:
    if event.all_day:
        local = event.start.astimezone(ZoneInfo(event.timezone)).date()
        start: dict[str, str] = {"date": local.isoformat()}
        end: dict[str, str] = {"date": (local + timedelta(days=1)).isoformat()}
    else:
        start = {"dateTime": event.start.isoformat(), "timeZone": event.timezone}
        end = {"dateTime": event.end.isoformat(), "timeZone": event.timezone}
    return {
        "summary": event.summary,
        "description": event.description,
        "location": event.location,
        "start": start,
        "end": end,
        "status": "confirmed",
        "extendedProperties": {"private": {"janusActivity": str(event.activity_id)}},
    }


def _graph_time(value: datetime) -> dict[str, str]:
    return {
        "dateTime": value.astimezone(UTC).replace(tzinfo=None).isoformat(),
        "timeZone": "UTC",
    }


def _graph_body(event: EventData) -> dict[str, Any]:
    if event.all_day:
        local = event.start.astimezone(ZoneInfo(event.timezone)).date()
        start = datetime.combine(local, datetime.min.time(), tzinfo=UTC)
        times = {"start": _graph_time(start), "end": _graph_time(start + timedelta(days=1))}
    else:
        times = {"start": _graph_time(event.start), "end": _graph_time(event.end)}
    return {
        "subject": event.summary,
        "body": {"contentType": "text", "content": event.description},
        "location": {"displayName": event.location},
        "isAllDay": event.all_day,
        **times,
    }


async def upsert_event(
    provider: str, access: str, external_id: str | None, event: EventData
) -> str:
    """Creates the event, or updates it when Janus already has one; returns its id."""
    if provider == "google":
        body = _google_body(event)
        if external_id is None:
            response = await _call(
                provider, access, "POST", GOOGLE_EVENTS, json={**body, "id": event.key}
            )
            if response.status_code in (200, 201):
                return str(response.json()["id"])
            if response.status_code != 409:
                raise _fail(provider, response)
            external_id = event.key  # Made by an earlier try whose answer was lost.
        response = await _call(
            provider, access, "PATCH", f"{GOOGLE_EVENTS}/{external_id}", json=body
        )
        if response.status_code in (404, 410):
            # Deleted in Google by the person: make it again under a fresh id.
            fresh = f"{event.key}r{hashlib.sha256(external_id.encode()).hexdigest()[:8]}"
            fresh = "".join(ch for ch in fresh if ch in "abcdefghijklmnopqrstuv0123456789")
            response = await _call(
                provider, access, "POST", GOOGLE_EVENTS, json={**body, "id": fresh}
            )
        if response.status_code not in (200, 201):
            raise _fail(provider, response)
        return str(response.json()["id"])
    body = _graph_body(event)
    if external_id is not None:
        response = await _call(
            provider, access, "PATCH", f"{GRAPH}/me/events/{external_id}", json=body
        )
        if response.status_code == 200:
            return external_id
        if response.status_code != 404:
            raise _fail(provider, response)
    response = await _call(
        provider, access, "POST", f"{GRAPH}/me/events", json={**body, "transactionId": event.key}
    )
    if response.status_code not in (200, 201):
        raise _fail(provider, response)
    return str(response.json()["id"])


async def delete_event(provider: str, access: str, external_id: str) -> None:
    url = (
        f"{GOOGLE_EVENTS}/{external_id}"
        if provider == "google"
        else f"{GRAPH}/me/events/{external_id}"
    )
    response = await _call(provider, access, "DELETE", url)
    if response.status_code not in (200, 204, 404, 410):
        raise _fail(provider, response)


# ── Reading busy times ────────────────────────────────────────────────────────────────────────


def _google_time(value: dict[str, Any], tz: str) -> datetime | None:
    if value.get("dateTime"):
        return datetime.fromisoformat(str(value["dateTime"]).replace("Z", "+00:00"))
    if value.get("date"):
        return datetime.combine(
            date.fromisoformat(str(value["date"])), datetime.min.time(), tzinfo=ZoneInfo(tz)
        )
    return None


def _graph_parse(value: dict[str, Any] | None) -> datetime | None:
    if not value or not value.get("dateTime"):
        return None
    text = str(value["dateTime"])[:26]
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


async def pull(provider: str, access: str, cursor: str | None, now: datetime, tz: str) -> Pulled:
    """Changes since the cursor (or everything in the window when there is none)."""
    changes: list[Change] = []
    if provider == "google":
        params: dict[str, str] = {"singleEvents": "true", "maxResults": "250"}
        if cursor:
            params["syncToken"] = cursor
        else:
            params["timeMin"] = (now - WINDOW_BACK).isoformat()
        for _ in range(MAX_PAGES):
            response = await _call(provider, access, "GET", GOOGLE_EVENTS, params=params)
            if response.status_code == 410:
                raise CursorGone()
            if response.status_code != 200:
                raise _fail(provider, response)
            body = response.json()
            for item in body.get("items") or []:
                ext = str(item.get("id") or "")
                if not ext:
                    continue
                start = _google_time(item.get("start") or {}, tz)
                end = _google_time(item.get("end") or {}, tz)
                free = (
                    item.get("status") == "cancelled" or item.get("transparency") == "transparent"
                )
                if free or start is None or end is None:
                    changes.append(Change(ext))
                else:
                    changes.append(Change(ext, start, end))
            if body.get("nextPageToken"):
                params = {**params, "pageToken": str(body["nextPageToken"])}
                continue
            token = body.get("nextSyncToken")
            if not token:
                raise ApiError("calendar_failed", "Google sent no sync token.", 502)
            return Pulled(changes, str(token), None)
        raise ApiError("calendar_failed", "Too many calendar changes at once; trying again.", 502)

    window_end: datetime | None = None
    if cursor:
        url = cursor
    else:
        window_end = now + WINDOW_AHEAD
        query = urlencode(
            {
                "startDateTime": (now - WINDOW_BACK).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "endDateTime": window_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        )
        url = f"{GRAPH}/me/calendarView/delta?{query}"
    for _ in range(MAX_PAGES):
        response = await _call(
            provider, access, "GET", url, headers={"Prefer": "odata.maxpagesize=50"}
        )
        if response.status_code == 410 or (
            response.status_code in (400, 404)
            and any(code in response.text for code in ("syncStateNotFound", "resyncRequired"))
        ):
            raise CursorGone()
        if response.status_code != 200:
            raise _fail(provider, response)
        body = response.json()
        for item in body.get("value") or []:
            ext = str(item.get("id") or "")
            if not ext:
                continue
            if "@removed" in item or item.get("isCancelled") or item.get("showAs") == "free":
                changes.append(Change(ext))
                continue
            start, end = _graph_parse(item.get("start")), _graph_parse(item.get("end"))
            changes.append(Change(ext, start, end) if start and end else Change(ext))
        if body.get("@odata.nextLink"):
            url = str(body["@odata.nextLink"])
            continue
        delta = body.get("@odata.deltaLink")
        if not delta:
            raise ApiError("calendar_failed", "Microsoft sent no delta link.", 502)
        return Pulled(changes, str(delta), window_end)
    raise ApiError("calendar_failed", "Too many calendar changes at once; trying again.", 502)
