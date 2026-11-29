"""Sign-in plumbing shared by the Google and Typeform plugins.

The OAuth `state` is sealed (encrypted and authenticated with the server's Fernet keys) and
carries who started the sign-in, for which company and plugin, the PKCE verifier and an expiry.
Nothing is stored before the provider sends the person back. The callback page posts the code and
state back to Janus as the signed-in person, and the state must name that same person and
company, so a link planted by someone else (login CSRF) cannot attach their account.
"""

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass
from typing import Any

import httpx
from cryptography.fernet import InvalidToken

from janus_api.core.errors import ApiError
from janus_api.core.security import cipher

STATE_TTL = 15 * 60

# Tests swap this for httpx.MockTransport. Production uses the default network transport.
TRANSPORT: httpx.AsyncBaseTransport | None = None


def client(timeout: float = 15) -> httpx.AsyncClient:
    """Calls to fixed provider hosts only (never a user-supplied address): no proxies from the
    environment, no redirects followed."""
    return httpx.AsyncClient(
        timeout=timeout, trust_env=False, follow_redirects=False, transport=TRANSPORT
    )


def pkce_pair() -> tuple[str, str]:
    """RFC 7636: a 43+ character verifier and its S256 challenge."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return verifier, challenge.decode()


@dataclass(frozen=True)
class State:
    tenant_id: int
    user_id: int
    plugin: str
    verifier: str
    extra: dict[str, Any]


def seal(state: State) -> str:
    body = {
        "t": state.tenant_id,
        "u": state.user_id,
        "p": state.plugin,
        "v": state.verifier,
        "x": state.extra,
        "n": secrets.token_urlsafe(8),
    }
    return cipher().encrypt(json.dumps(body, separators=(",", ":")).encode()).decode()


def open_state(token: str, *, tenant_id: int, user_id: int, plugins: set[str]) -> State:
    try:
        raw = cipher().decrypt(token.encode(), ttl=STATE_TTL)
        body = json.loads(raw)
    except (InvalidToken, ValueError) as error:
        raise ApiError(
            "oauth_state_invalid", "That sign-in link has expired. Start again from Plugins.", 400
        ) from error
    if body.get("t") != tenant_id or body.get("u") != user_id or body.get("p") not in plugins:
        raise ApiError(
            "oauth_state_invalid",
            "This sign-in was started by someone else or for another company. Start again.",
            400,
        )
    return State(body["t"], body["u"], body["p"], body["v"], dict(body.get("x") or {}))


def seal_secret(value: str) -> str:
    return cipher().encrypt(value.encode()).decode()


def unseal_secret(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return cipher().decrypt(value.encode()).decode()
    except InvalidToken:
        return None


def retry_after(response: httpx.Response, default: int) -> int:
    value = response.headers.get("Retry-After", "")
    return max(default, min(int(value), 3600)) if value.isdigit() else default


def tokens_of(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}
