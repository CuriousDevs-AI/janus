"""Meta's Graph API, for Lead Ads, Messenger and Instagram Direct.

One host (graph.facebook.com), one pinned version (JANUS_META_GRAPH_VERSION), tokens only in the
Authorization header (never in a URL, so never in a log), and appsecret_proof on every call made
with a token ("Require App Secret" may be switched on in the app):
https://developers.facebook.com/docs/graph-api/securing-requests

Errors are sorted into what Janus does next, from Meta's error-handling guide
(https://developers.facebook.com/docs/graph-api/guides/error-handling) and rate-limiting guide
(https://developers.facebook.com/docs/graph-api/overview/rate-limiting):

  token       190 / 102: the sign-in expired or was removed (subcodes 458-467): connect again
  permission  10, 200-299: a permission or Page role is missing: connect again or grant it
  rate        4, 17, 32, 613, 80000-80014: slow down; X-Business-Use-Case-Usage says for how long
  transient   1, 2, Meta's own 5xx: try again shortly
  gone        100 / 33: the object does not exist or cannot be loaded (a lead older than Meta keeps)
  rejected    anything else Meta refused
"""

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any, Literal

import httpx

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import random_token

GRAPH = "https://graph.facebook.com"
DIALOG = "https://www.facebook.com"
# Tests swap in httpx.MockTransport; production uses the real network.
transport: httpx.AsyncBaseTransport | None = None

Kind = Literal["token", "permission", "rate", "transient", "gone", "rejected"]
RATE_CODES = {4, 17, 32, 613} | set(range(80000, 80015))
TOKEN_CODES = {190, 102}
PATH = re.compile(r"^[A-Za-z0-9_]+(/[A-Za-z0-9_]+)*$")

WORDS: dict[Kind, str] = {
    "token": "The Facebook sign-in has expired or was removed. Connect Meta again.",
    "permission": "Facebook no longer lets Janus do this: a permission or Page role was "
    "removed. Connect Meta again and allow everything asked.",
    "rate": "Meta asked Janus to slow down for a while. Janus tries again by itself.",
    "transient": "Meta did not answer properly. Janus tries again by itself.",
    "gone": "Meta no longer has it (Meta keeps leads for 90 days) or it cannot be read.",
    "rejected": "Meta refused the request.",
}


class MetaError(ApiError):
    """A Graph API failure, sorted into what to do next (see the module notes)."""

    def __init__(
        self,
        kind: Kind,
        *,
        code: int | None = None,
        subcode: int | None = None,
        detail: str = "",
        retry_minutes: int = 0,
    ) -> None:
        status = 502 if kind == "transient" else 429 if kind == "rate" else 422
        message = WORDS[kind] if not detail else f"{WORDS[kind]} ({detail})"
        super().__init__(f"meta_{kind}", message, status)
        self.kind, self.meta_code, self.subcode = kind, code, subcode
        self.retry_minutes = retry_minutes


def as_dict(value: object) -> dict[str, Any]:
    """The value when Meta sent an object, else an empty one."""
    return value if isinstance(value, dict) else {}


def configured() -> bool:
    s = get_settings()
    return bool(s.meta_app_id and s.meta_secret and s.meta_graph_version)


def version() -> str:
    value = get_settings().meta_graph_version
    if not value:
        raise ApiError("meta_not_configured", "Meta is not set up on this Janus server.", 503)
    return value


def proof(token: str) -> str:
    """appsecret_proof: HMAC-SHA256 of the access token, keyed with the app secret."""
    return hmac.new(get_settings().meta_secret.encode(), token.encode(), hashlib.sha256).hexdigest()


def app_token() -> str:
    """The app access token ("app-id|app-secret"), for debug_token. Never leaves the server."""
    s = get_settings()
    return f"{s.meta_app_id}|{s.meta_secret}"


def classify(status: int, error: dict[str, Any]) -> Kind:
    code = error.get("code")
    subcode = error.get("error_subcode")
    if code in TOKEN_CODES:
        return "token"
    if code in RATE_CODES:
        return "rate"
    if code == 10 or (isinstance(code, int) and 200 <= code <= 299):
        return "permission"
    if code == 100 and subcode == 33:
        return "gone"
    if code in (1, 2) or error.get("is_transient") is True or status >= 500:
        return "transient"
    return "rejected"


def _retry_minutes(headers: httpx.Headers) -> int:
    """How long Meta says to wait (X-Business-Use-Case-Usage estimated_time_to_regain_access)."""
    raw = headers.get("x-business-use-case-usage")
    if not raw:
        return 0
    try:
        usage = json.loads(raw)
    except ValueError:
        return 0
    wait = 0
    if isinstance(usage, dict):
        for entries in usage.values():
            for entry in entries if isinstance(entries, list) else []:
                value = (
                    entry.get("estimated_time_to_regain_access") if isinstance(entry, dict) else 0
                )
                if isinstance(value, int):
                    wait = max(wait, value)
    return wait


async def call(
    method: str,
    path: str,
    token: str | None,
    *,
    params: dict[str, str] | None = None,
    data: dict[str, Any] | None = None,
    timeout: float = 20,
) -> dict[str, Any]:
    if not PATH.fullmatch(path):
        raise ApiError("invalid_meta_id", "That Facebook id is not valid.", 422)
    query = dict(params or {})
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        if get_settings().meta_secret:
            query["appsecret_proof"] = proof(token)
    try:
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, transport=transport
        ) as client:
            response = await client.request(
                method,
                f"{GRAPH}/{version()}/{path}",
                params=query,
                json=data if data is not None else None,
                headers=headers,
            )
    except httpx.RequestError as error:
        raise MetaError("transient", detail="no answer") from error
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        failure = as_dict(body["error"])
        kind = classify(response.status_code, failure)
        code = failure.get("code") if isinstance(failure.get("code"), int) else None
        subcode = (
            failure.get("error_subcode") if isinstance(failure.get("error_subcode"), int) else None
        )
        raise MetaError(
            kind,
            code=code,
            subcode=subcode,
            detail=f"code {code}" + (f"/{subcode}" if subcode else "") if code else "",
            retry_minutes=_retry_minutes(response.headers),
        )
    if response.status_code >= 500:
        raise MetaError("transient", detail=f"HTTP {response.status_code}")
    if not response.is_success or not isinstance(body, dict):
        raise MetaError("rejected", detail=f"HTTP {response.status_code}")
    return body


async def pages(
    path: str,
    token: str,
    params: dict[str, str],
    *,
    limit: int = 20,
    after: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Up to `limit` pages of a Graph edge (cursor paging). Returns the rows and the cursor to
    carry on from, or None when the edge is finished."""
    rows: list[dict[str, Any]] = []
    cursor = after
    for _ in range(limit):
        query = dict(params)
        if cursor:
            query["after"] = cursor
        body = await call("GET", path, token, params=query)
        data = body.get("data")
        if isinstance(data, list):
            rows.extend(r for r in data if isinstance(r, dict))
        paging = as_dict(body.get("paging"))
        cursors = as_dict(paging.get("cursors"))
        nxt = cursors.get("after")
        if not paging.get("next") or not isinstance(nxt, str) or not nxt:
            return rows, None
        cursor = nxt
    return rows, cursor


# ── Facebook Login for Business ──────────────────────────────────────────────────────────────
# https://developers.facebook.com/docs/facebook-login/facebook-login-for-business
# https://developers.facebook.com/docs/facebook-login/guides/advanced/manual-flow


def redirect_uri() -> str:
    """Registered in the app (Facebook Login for Business → Settings → Valid OAuth Redirect
    URIs). Meta sends the person back here with ?code&state; the page hands both to the API."""
    return f"{get_settings().frontend_url.rstrip('/')}/plugins/meta/callback"


STATE_TTL = 15 * 60


def sign_state(tenant_id: int, user_id: int, purpose: str) -> str:
    """CSRF state for the login dialog: who started it, for what, until when. Signed with the
    server's secret; checked against the signed-in person when Meta sends them back."""
    body = json.dumps(
        {
            "t": tenant_id,
            "u": user_id,
            "p": purpose,
            "e": int(time.time()) + STATE_TTL,
            "n": random_token()[:16],
        },
        separators=(",", ":"),
    ).encode()
    payload = base64.urlsafe_b64encode(body).decode().rstrip("=")
    return f"{payload}.{_state_mac(payload)}"


def _state_mac(payload: str) -> str:
    key = get_settings().jwt_secret.get_secret_value().encode()
    mac = hmac.new(key, b"meta-login:" + payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


def check_state(state: str, tenant_id: int, user_id: int) -> str:
    """The purpose the login was started for, if this state is genuine, fresh and this person's."""
    bad = ApiError(
        "invalid_state",
        "This Facebook sign-in was not started here or took too long. Start again.",
        400,
    )
    payload, _, mac = state.partition(".")
    if (
        not payload
        or not mac
        or not hmac.compare_digest(mac.encode(), _state_mac(payload).encode())
    ):
        raise bad
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError as error:
        raise bad from error
    if (
        not isinstance(data, dict)
        or data.get("t") != tenant_id
        or data.get("u") != user_id
        or not isinstance(data.get("e"), int)
        or data["e"] < time.time()
        or data.get("p") not in ("leads", "messenger", "instagram")
    ):
        raise bad
    return str(data["p"])


def login_url(config_id: str, state: str) -> str:
    """The Facebook Login for Business dialog for one configuration (config_id replaces scope;
    a system-user configuration needs response_type=code and override_default_response_type)."""
    query = httpx.QueryParams(
        {
            "client_id": get_settings().meta_app_id,
            "redirect_uri": redirect_uri(),
            "state": state,
            "config_id": config_id,
            "response_type": "code",
            "override_default_response_type": "true",
        }
    )
    return f"{DIALOG}/{version()}/dialog/oauth?{query}"


async def exchange_code(code: str) -> str:
    """The code from the dialog → an access token (server to server, with the app secret)."""
    s = get_settings()
    body = await call(
        "GET",
        "oauth/access_token",
        None,
        params={
            "client_id": s.meta_app_id,
            "client_secret": s.meta_secret,
            "redirect_uri": redirect_uri(),
            "code": code,
        },
    )
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise MetaError("rejected", detail="no token")
    return token


async def long_lived(token: str) -> tuple[str, int | None]:
    """A user token → a long-lived one (about 60 days); its lifetime in seconds.
    https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived"""
    s = get_settings()
    body = await call(
        "GET",
        "oauth/access_token",
        None,
        params={
            "grant_type": "fb_exchange_token",
            "client_id": s.meta_app_id,
            "client_secret": s.meta_secret,
            "fb_exchange_token": token,
        },
    )
    fresh = body.get("access_token")
    if not isinstance(fresh, str) or not fresh:
        raise MetaError("rejected", detail="no long-lived token")
    expires = body.get("expires_in")
    return fresh, expires if isinstance(expires, int) else None


async def debug(token: str) -> dict[str, Any]:
    """What Meta says about a token: type (USER / SYSTEM_USER), is_valid, expires_at (0 never),
    scopes. Called with the app token, from the server only."""
    body = await call("GET", "debug_token", app_token(), params={"input_token": token})
    data = body.get("data")
    return data if isinstance(data, dict) else {}
