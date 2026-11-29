"""Gmail / Google Workspace mailboxes through the Gmail API, signed in by the admin.

Behind settings: gmail.readonly is a restricted scope, so a public app needs Google's
restricted-scope verification and a yearly CASA security assessment
(https://support.google.com/cloud/answer/13465431). Until JANUS_GMAIL_APPROVED is on (and the
Google client is set), the plugin says it is waiting for Google's approval.

Sign-in: OAuth 2.0 web server flow with access_type=offline and prompt=consent so a refresh token
is returned, state for CSRF, PKCE S256 (Google documents it for installed apps; its endpoint
accepts it for web clients too). https://developers.google.com/identity/protocols/oauth2/web-server
Scopes: openid email, gmail.readonly (read the inbox; users.getProfile) and gmail.send (send).
https://developers.google.com/workspace/gmail/api/auth/scopes
Revoke on disconnect: POST https://oauth2.googleapis.com/revoke.

Reading: history polling (users.history.list, historyTypes=messageAdded, labelId=INBOX) from the
historyId of users.getProfile; a 404 means the id is too old and a short full sync runs again
(users.messages.list q="in:inbox newer_than:Nd"). https://developers.google.com/workspace/gmail/api/guides/sync
Push through users.watch needs a Cloud Pub/Sub topic per deployment; Google's docs keep periodic
history.list as the fallback anyway, so Janus polls every few minutes and does not need Pub/Sub.
Quota: history.list 2 units, messages.get (raw) 60 units, messages.send 100 units; 429 and
rateLimitExceeded 403 back off. https://developers.google.com/workspace/gmail/api/reference/quota

Sending: users.messages.send with the raw RFC 2822 message; a reply joins the customer's thread
when threadId is set and In-Reply-To / References and Subject match.
https://developers.google.com/workspace/gmail/api/guides/sending
"""

import base64
from typing import Any
from urllib.parse import urlencode

import httpx

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.plugins.providers import mail_oauth
from janus_api.plugins.providers.mail_oauth import RetryLater, SignInExpired, Tokens

SCOPES = (
    "openid email https://www.googleapis.com/auth/gmail.readonly "
    "https://www.googleapis.com/auth/gmail.send"
)
API = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
NAME = "Google"
PAGE = 25


def configured() -> str | None:
    settings = get_settings()
    if not (settings.google_client_id and settings.google_client_secret.get_secret_value()):
        return (
            "Waiting for Google approval: Janus's Google app is not set up on this server yet. "
            "Use forwarding or IMAP with an app password meanwhile."
        )
    if not settings.gmail_approved:
        return (
            "Waiting for Google approval: reading Gmail needs Google's restricted-scope review "
            "and a security assessment of Janus. Use forwarding or IMAP with an app password "
            "meanwhile."
        )
    return None


def authorize_url(state: str) -> str:
    params = {
        "client_id": get_settings().google_client_id,
        "redirect_uri": mail_oauth.redirect_uri("gmail"),
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": mail_oauth.challenge(state),
        "code_challenge_method": "S256",
    }
    return f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"


async def _token(form: dict[str, str]) -> Tokens:
    settings = get_settings()
    form = {
        **form,
        "client_id": settings.google_client_id,
        "client_secret": settings.google_client_secret.get_secret_value(),
    }
    async with mail_oauth.client() as http:
        try:
            response = await http.post(TOKEN_URL, data=form)
        except httpx.HTTPError as error:
            raise ApiError(
                "provider_unreachable", "Google sign-in could not be reached.", 502
            ) from error
    body: dict[str, Any] = response.json() if response.content else {}
    if response.status_code != 200:
        if body.get("error") in {"invalid_grant", "unauthorized_client"}:
            raise SignInExpired(NAME)
        raise ApiError("oauth_failed", "Google did not accept the sign-in. Try again.", 422)
    granted = set(str(body.get("scope", "")).split())
    if (
        "scope" in body
        and not {
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.send",
        }
        <= granted
    ):
        raise ApiError(
            "oauth_scopes_missing",
            "Allow Janus to read and send email on Google's screen (both boxes), then try again.",
            422,
        )
    return Tokens(
        access_token=str(body.get("access_token", "")),
        refresh_token=str(body.get("refresh_token", "")),
        expires_in=int(body.get("expires_in", 3600)),
    )


async def exchange(code: str, state: str) -> Tokens:
    tokens = await _token(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": mail_oauth.redirect_uri("gmail"),
            "code_verifier": mail_oauth.verifier(state),
        }
    )
    if not tokens.refresh_token:
        raise ApiError("oauth_failed", "Google gave no lasting sign-in. Try again.", 422)
    return tokens


async def refresh(refresh_token: str) -> Tokens:
    tokens = await _token({"grant_type": "refresh_token", "refresh_token": refresh_token})
    return Tokens(tokens.access_token, tokens.refresh_token or refresh_token, tokens.expires_in)


async def revoke(token: str) -> None:
    async with mail_oauth.client(15) as http:
        try:
            await http.post(REVOKE_URL, data={"token": token})
        except httpx.HTTPError:
            pass  # Janus forgets the token either way.


async def _call(access: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
    async with mail_oauth.client(60) as http:
        try:
            response = await http.request(
                method, f"{API}{path}", headers={"Authorization": f"Bearer {access}"}, **kwargs
            )
        except httpx.HTTPError as error:
            raise ApiError("provider_unreachable", "Gmail did not answer.", 502) from error
    if response.status_code == 401:
        raise SignInExpired(NAME)
    if response.status_code == 429 or (
        response.status_code == 403 and "ateLimitExceeded" in response.text
    ):
        raise RetryLater(mail_oauth.retry_after(response))
    return response


async def profile(access: str) -> tuple[str, str]:
    """(email address, current historyId)."""
    response = await _call(access, "GET", "/profile")
    if response.status_code != 200:
        raise ApiError("oauth_failed", "Gmail did not say which mailbox this is.", 422)
    body = response.json()
    return str(body.get("emailAddress", "")).lower(), str(body.get("historyId", ""))


async def recent(access: str, days: int) -> list[str]:
    response = await _call(
        access,
        "GET",
        "/messages",
        params={"q": f"in:inbox newer_than:{days}d", "maxResults": PAGE},
    )
    if response.status_code != 200:
        raise ApiError("provider_error", f"Gmail answered {response.status_code}.", 502)
    return [str(m["id"]) for m in response.json().get("messages", []) if m.get("id")]


async def history(access: str, start: str, page: str | None) -> tuple[list[str], str | None, str]:
    """(added inbox message ids, next page token, latest historyId)."""
    params: dict[str, Any] = {
        "startHistoryId": start,
        "historyTypes": "messageAdded",
        "labelId": "INBOX",
        "maxResults": 100,
    }
    if page:
        params["pageToken"] = page
    response = await _call(access, "GET", "/history", params=params)
    if response.status_code == 404:
        raise ResyncNeeded()
    if response.status_code != 200:
        raise ApiError("provider_error", f"Gmail answered {response.status_code}.", 502)
    body = response.json()
    ids: list[str] = []
    for record in body.get("history", []):
        for added in record.get("messagesAdded", []) if isinstance(record, dict) else []:
            message = added.get("message", {}) if isinstance(added, dict) else {}
            if message.get("id") and str(message["id"]) not in ids:
                ids.append(str(message["id"]))
    return ids, body.get("nextPageToken"), str(body.get("historyId") or start)


class ResyncNeeded(ApiError):
    def __init__(self) -> None:
        super().__init__("resync_needed", "The mailbox sync has to start again.", 409)


async def raw(access: str, message_id: str) -> bytes | None:
    response = await _call(access, "GET", f"/messages/{message_id}", params={"format": "raw"})
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise ApiError("provider_error", f"Gmail answered {response.status_code}.", 502)
    data = str(response.json().get("raw", ""))
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)) if data else None


async def thread_of(access: str, message_id_header: str) -> str | None:
    """The Gmail thread of the customer's mail we are answering (by its Message-ID)."""
    response = await _call(
        access,
        "GET",
        "/messages",
        params={"q": f"rfc822msgid:{message_id_header.strip('<>')}", "maxResults": 1},
    )
    if response.status_code != 200:
        return None
    found = response.json().get("messages") or []
    return str(found[0].get("threadId")) if found and found[0].get("threadId") else None


async def send(access: str, message: bytes, thread_id: str | None) -> str | None:
    body: dict[str, Any] = {"raw": base64.urlsafe_b64encode(message).decode()}
    if thread_id:
        body["threadId"] = thread_id
    response = await _call(access, "POST", "/messages/send", json=body)
    if response.status_code == 200:
        return str(response.json().get("id") or "") or None
    if response.status_code == 429:
        raise ApiError("provider_rate_limited", "Gmail asked Janus to wait; retry soon.", 422)
    raise ApiError("email_send_refused", f"Gmail refused the email ({response.status_code}).", 422)
