"""Sign-in plumbing shared by Microsoft 365 and Gmail mailboxes.

The OAuth `state` is signed by Janus (HMAC-SHA256 with the server's secret) and names the
company, the person who started, the provider and when it expires (10 minutes). Finishing needs
the same person, signed in to the same company, so a code cannot be injected into someone else's
session (CSRF). The PKCE verifier (RFC 7636, S256) is derived from the state's nonce with the
same secret, so nothing has to be stored between the two steps.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

import httpx

from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError

STATE_SECONDS = 600
# Tests swap in httpx.MockTransport here.
transport: httpx.AsyncBaseTransport | None = None


def client(timeout: float = 30) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=transport)


def _key(purpose: str) -> bytes:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    return hmac.new(secret, f"janus-mail-oauth:{purpose}".encode(), hashlib.sha256).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True)
class State:
    tenant_id: int
    user_id: int
    provider: str
    nonce: str


def make_state(tenant_id: int, user_id: int, provider: str) -> str:
    body = _b64(
        json.dumps(
            {
                "t": tenant_id,
                "u": user_id,
                "p": provider,
                "n": secrets.token_urlsafe(16),
                "e": int(time.time()) + STATE_SECONDS,
            },
            separators=(",", ":"),
        ).encode()
    )
    signature = _b64(hmac.new(_key("state"), body.encode(), hashlib.sha256).digest())
    return f"{body}.{signature}"


def read_state(value: str, tenant_id: int, user_id: int, provider: str) -> State:
    refused = ApiError(
        "oauth_state_invalid",
        "This sign-in link has expired or was started by someone else. Start again.",
        400,
    )
    body, _, signature = value.partition(".")
    if not body or len(value) > 1000:
        raise refused
    expected = _b64(hmac.new(_key("state"), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise refused
    try:
        data = json.loads(_unb64(body))
    except ValueError as error:
        raise refused from error
    if (
        data.get("t") != tenant_id
        or data.get("u") != user_id
        or data.get("p") != provider
        or int(data.get("e", 0)) < time.time()
    ):
        raise refused
    return State(tenant_id, user_id, provider, str(data.get("n", "")))


def verifier(state: str) -> str:
    """The PKCE code verifier for a state (43 characters, RFC 7636 section 4.1)."""
    return _b64(hmac.new(_key("pkce"), state.encode(), hashlib.sha256).digest())


def challenge(state: str) -> str:
    return _b64(hashlib.sha256(verifier(state).encode()).digest())


def redirect_uri(provider: str) -> str:
    """Where the provider sends the admin back: a Janus page that hands the code to the API.
    Register exactly this address in the Microsoft / Google app."""
    return f"{get_settings().frontend_url.rstrip('/')}/plugins/oauth/{provider}"


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_in: int


class SignInExpired(ApiError):
    """The provider refused the refresh token: someone has to sign in again."""

    def __init__(self, provider: str) -> None:
        super().__init__(
            "oauth_reconnect",
            f"{provider} sign-in has expired or was withdrawn: sign in again in Plugins.",
            422,
        )


class RetryLater(ApiError):
    """The provider asked Janus to slow down (429 Retry-After, or a rate-limit 403)."""

    def __init__(self, seconds: int) -> None:
        super().__init__("provider_rate_limited", "The provider asked Janus to wait.", 429)
        self.seconds = max(30, min(seconds, 3600))


def retry_after(response: httpx.Response) -> int:
    value = response.headers.get("Retry-After", "")
    return int(value) if value.isdigit() else 120
