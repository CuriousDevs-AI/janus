"""Microsoft 365 / Outlook.com mailboxes through Microsoft Graph, signed in by the admin.

Sign-in: Microsoft identity platform v2 authorization code flow with PKCE, multi-tenant
(tenant "common"), delegated scopes Mail.Read, Mail.Send, offline_access, User.Read.
https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow
Refresh tokens replace themselves on every use (keep the new one) and last 90 days by default:
https://learn.microsoft.com/en-us/entra/identity-platform/refresh-tokens

Reading: delta query on the Inbox, polled by the worker every few minutes (a supported pull
model; no public endpoint or subscription renewal needed). The first sync is limited with
$filter=receivedDateTime ge, the only filter delta allows; the whole deltaLink is kept as the
cursor; 410 Gone / syncStateNotFound start again. Raw MIME per message via /messages/{id}/$value
so mail is parsed exactly like forwarded mail.
https://learn.microsoft.com/en-us/graph/api/message-delta?view=graph-rest-1.0
https://learn.microsoft.com/en-us/graph/delta-query-messages
https://learn.microsoft.com/en-us/graph/outlook-get-mime-message
Throttling (10,000 requests per 10 minutes per app per mailbox, 4 concurrent): 429 waits for
Retry-After. https://learn.microsoft.com/en-us/graph/throttling-limits

Sending: /me/sendMail in MIME mode (base64 MIME, Content-Type text/plain), so the reply carries
Janus's Message-ID, In-Reply-To and References and threads in the customer's mail app; JSON
sendMail allows only x- custom headers. Saved to Sent Items. 202 Accepted.
https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0

Disconnect: Graph has no per-app revoke of a delegated refresh token; Janus deletes its tokens and
the admin may remove Janus in My Apps (https://myapps.microsoft.com).
"""

import base64
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.plugins.providers import mail_oauth
from janus_api.plugins.providers.mail_oauth import RetryLater, SignInExpired, Tokens

SCOPES = "openid profile email offline_access User.Read Mail.Read Mail.Send"
GRAPH = "https://graph.microsoft.com/v1.0"
PAGE = 25
NAME = "Microsoft"


def configured() -> str | None:
    settings = get_settings()
    if settings.microsoft_client_id and settings.microsoft_client_secret.get_secret_value():
        return None
    return (
        "Waiting for Microsoft approval: Janus's Microsoft app (publisher verification) is not "
        "set up on this server yet. Use forwarding or IMAP meanwhile."
    )


def _login() -> str:
    return f"https://login.microsoftonline.com/{get_settings().microsoft_tenant}/oauth2/v2.0"


def authorize_url(state: str) -> str:
    params = {
        "client_id": get_settings().microsoft_client_id,
        "response_type": "code",
        "redirect_uri": mail_oauth.redirect_uri("microsoft"),
        "response_mode": "query",
        "scope": SCOPES,
        "state": state,
        "code_challenge": mail_oauth.challenge(state),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{_login()}/authorize?{urlencode(params)}"


async def _token(form: dict[str, str]) -> Tokens:
    settings = get_settings()
    form = {
        **form,
        "client_id": settings.microsoft_client_id,
        "client_secret": settings.microsoft_client_secret.get_secret_value(),
        "scope": SCOPES,
    }
    async with mail_oauth.client() as http:
        try:
            response = await http.post(f"{_login()}/token", data=form)
        except httpx.HTTPError as error:
            raise ApiError(
                "provider_unreachable", "Microsoft sign-in could not be reached.", 502
            ) from error
    body: dict[str, Any] = response.json() if response.content else {}
    if response.status_code != 200:
        # invalid_grant (AADSTS70008 expired, 50173 password changed), interaction_required,
        # consent_required: the person has to sign in again. Never branch on the description.
        if body.get("error") in {"invalid_grant", "interaction_required", "consent_required"}:
            raise SignInExpired(NAME)
        raise ApiError("oauth_failed", "Microsoft did not accept the sign-in. Try again.", 422)
    return Tokens(
        access_token=str(body.get("access_token", "")),
        refresh_token=str(body.get("refresh_token", "")),
        expires_in=int(body.get("expires_in", 3600)),
    )


async def exchange(code: str, state: str) -> Tokens:
    return await _token(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": mail_oauth.redirect_uri("microsoft"),
            "code_verifier": mail_oauth.verifier(state),
        }
    )


async def refresh(refresh_token: str) -> Tokens:
    tokens = await _token({"grant_type": "refresh_token", "refresh_token": refresh_token})
    if not tokens.refresh_token:
        tokens = Tokens(tokens.access_token, refresh_token, tokens.expires_in)
    return tokens


async def _get(access: str, url: str, **headers: str) -> httpx.Response:
    async with mail_oauth.client() as http:
        try:
            response = await http.get(url, headers={"Authorization": f"Bearer {access}", **headers})
        except httpx.HTTPError as error:
            raise ApiError(
                "provider_unreachable", "Microsoft Graph did not answer.", 502
            ) from error
    if response.status_code == 429:
        raise RetryLater(mail_oauth.retry_after(response))
    if response.status_code == 401:
        raise SignInExpired(NAME)
    return response


async def me(access: str) -> tuple[str, str]:
    """(email address, display name) of the signed-in mailbox."""
    response = await _get(access, f"{GRAPH}/me?$select=mail,userPrincipalName,displayName")
    if response.status_code != 200:
        raise ApiError("oauth_failed", "Microsoft did not say which mailbox this is.", 422)
    body = response.json()
    address = str(body.get("mail") or body.get("userPrincipalName") or "").lower()
    if "@" not in address:
        raise ApiError("oauth_failed", "This Microsoft account has no mailbox.", 422)
    return address, str(body.get("displayName") or "")


def first_link(since: datetime) -> str:
    query = urlencode(
        {
            "$select": "id,internetMessageId,receivedDateTime",
            "$filter": f"receivedDateTime ge {since.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        }
    )
    return f"{GRAPH}/me/mailFolders('inbox')/messages/delta?{query}"


async def delta(access: str, link: str) -> tuple[list[str], str, bool]:
    """(new message ids, the link to keep, finished) for one page. finished: the link is a
    deltaLink (caught up); otherwise it is the nextLink to read on the next run."""
    if not link.startswith(GRAPH + "/"):
        raise ApiError("invalid_cursor", "The saved Microsoft sync position is not valid.", 422)
    response = await _get(
        access,
        link,
        Prefer=f'odata.maxpagesize={PAGE}, IdType="ImmutableId"',
    )
    if response.status_code == 410 or (
        response.status_code in (400, 404) and "syncStateNotFound" in response.text
    ):
        raise ResyncNeeded()
    if response.status_code != 200:
        raise ApiError("provider_error", f"Microsoft Graph answered {response.status_code}.", 502)
    body = response.json()
    ids = [
        str(item["id"])
        for item in body.get("value", [])
        if isinstance(item, dict) and item.get("id") and "@removed" not in item
    ]
    if body.get("@odata.nextLink"):
        return ids, str(body["@odata.nextLink"]), False
    return ids, str(body.get("@odata.deltaLink") or link), True


class ResyncNeeded(ApiError):
    def __init__(self) -> None:
        super().__init__("resync_needed", "The mailbox sync has to start again.", 409)


async def mime(access: str, message_id: str) -> bytes | None:
    response = await _get(
        access, f"{GRAPH}/me/messages/{message_id}/$value", Prefer='IdType="ImmutableId"'
    )
    if response.status_code == 404:
        return None  # moved or deleted since the delta page
    if response.status_code != 200:
        raise ApiError("provider_error", f"Microsoft Graph answered {response.status_code}.", 502)
    return response.content


async def send_mime(access: str, raw: bytes) -> None:
    async with mail_oauth.client(60) as http:
        try:
            response = await http.post(
                f"{GRAPH}/me/sendMail",
                content=base64.b64encode(raw),
                headers={"Authorization": f"Bearer {access}", "Content-Type": "text/plain"},
            )
        except httpx.HTTPError as error:
            raise ApiError(
                "provider_unknown_result", "Microsoft did not answer the send.", 502
            ) from error
    if response.status_code == 202:
        return
    if response.status_code == 401:
        raise SignInExpired(NAME)
    if response.status_code == 429:
        raise ApiError("provider_rate_limited", "Microsoft asked Janus to wait; retry soon.", 422)
    raise ApiError(
        "email_send_refused", f"Microsoft refused the email ({response.status_code}).", 422
    )


def sign_in_lasts() -> timedelta:
    """How long a Microsoft refresh token lasts unused (the default; tenants may shorten it)."""
    return timedelta(days=90)
