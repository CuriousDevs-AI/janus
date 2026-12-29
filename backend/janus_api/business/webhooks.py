"""A workflow calling another app: one signed JSON POST to an https address on the public internet.

- Only https, never to the company's own network: the host is looked up first and refused when
  any of its addresses is private, loopback, link-local, shared or otherwise not public, and the
  request then goes to the address that was checked (the name is kept for TLS), so a name that
  changes its answer between the check and the call cannot reach inside.
- Signed: `X-Janus-Signature: sha256=<hex>` is an HMAC-SHA256 of "<timestamp>.<body>" with the
  workflow's signing secret (shown to people who manage automations, on the step). The receiver
  checks it, and `X-Janus-Timestamp` is recent, to know the call came from Janus.
  `X-Janus-Delivery` is the same on every try of one step of one run, so a receiver can ignore a
  repeat.
- 10 seconds to answer, no redirects followed. A busy or broken answer (HTTP 429 or 5xx, a time
  out, no connection) is worth trying again: the run sleeps and tries again (engine.RetryLater).
  Any other answer is final, and its HTTP code shows in the run's history.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from janus_api.core.config import get_settings

# Tests set a MockTransport here, and RESOLVE to a fake lookup; production uses the network.
TRANSPORT: httpx.AsyncBaseTransport | None = None
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_URL = 2000
BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".intranet",
    ".lan",
    ".home",
    ".corp",
    ".arpa",
)
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


class WebhookError(Exception):
    def __init__(
        self, code: str, message: str, *, retry: bool = False, status: int | None = None
    ) -> None:
        super().__init__(message)
        self.code, self.message, self.retry = code, message, retry
        # The receiver's HTTP code, when it answered (outbound webhooks show it in their log).
        self.status = status


def _ip(text: str) -> Address | None:
    try:
        address = ipaddress.ip_address(text.strip("[]").split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _private(address: Address) -> bool:
    return not address.is_global or address.is_multicast


def url_problem(url: str) -> str | None:
    """Why an address cannot be called, in words, from the address alone (no lookup)."""
    url = url.strip()
    if len(url) > MAX_URL:
        return "the address is too long."
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "the address is not a web address."
    if parts.scheme != "https":
        return "the address must start with https://."
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return "the address has no host name."
    if parts.username or parts.password:
        return "the address must not carry a user name or password."
    if port is not None and not 1 <= port <= 65535:
        return "the address has a wrong port."
    literal = _ip(host)
    if literal is not None:
        if _private(literal):
            return "the address is on a private or local network, which Janus never calls."
        return None
    if host == "localhost" or host.endswith(BLOCKED_SUFFIXES) or "." not in host:
        return "the address is on a private or local network, which Janus never calls."
    return None


async def resolve(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(item[4][0]) for item in found))


RESOLVE = resolve


async def checked_address(url: str) -> tuple[str, str, int]:
    """The host, the public address to call it on, and the port; WebhookError when it may not be
    called."""
    problem = url_problem(url)
    if problem:
        raise WebhookError("webhook_address", "This webhook cannot be called: " + problem)
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().rstrip(".")
    port = parts.port or 443
    literal = _ip(host)
    if literal is not None:
        return host, str(literal), port
    try:
        addresses = await RESOLVE(host, port)
    except OSError as error:
        raise WebhookError(
            "webhook_unknown_host", f"{host} could not be found.", retry=True
        ) from error
    parsed = [address for address in (_ip(item) for item in addresses) if address is not None]
    if not parsed:
        raise WebhookError("webhook_unknown_host", f"{host} could not be found.", retry=True)
    if any(_private(address) for address in parsed):
        raise WebhookError(
            "webhook_private_address",
            f"{host} points to a private or local network address, which Janus never calls.",
        )
    return host, str(parsed[0]), port


async def pinned(url: str) -> tuple[str, str, str]:
    """The host, the address to send the request to (the checked public address, so the name
    cannot answer differently on the call), and the Host header; WebhookError as checked_address.
    Send with `extensions={"sni_hostname": host}` so TLS still checks the name."""
    host, address, port = await checked_address(url)
    parts = urlsplit(url.strip())
    shown = f"[{address}]" if ":" in address else address
    target = urlunsplit(("https", f"{shown}:{port}", parts.path or "/", parts.query, ""))
    return host, target, host if port == 443 else f"{host}:{port}"


def signing_secret(tenant_id: int, workflow_id: int, generation: int = 1) -> str:
    """The workflow's signing secret: derived, never stored, and new for each generation (making a
    new secret on the step moves the generation on, and the old one stops working)."""
    key = get_settings().jwt_secret.get_secret_value().encode()
    message = f"janus-workflow-webhook:{tenant_id}:{workflow_id}:{generation}".encode()
    return "whsec_" + hmac.new(key, message, hashlib.sha256).hexdigest()[:48]


def signature(secret: str, timestamp: str, body: bytes) -> str:
    signed = timestamp.encode() + b"." + body
    return "sha256=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()


async def post(
    url: str,
    payload: dict[str, Any],
    secret: str | None,
    delivery: str,
    *,
    headers: dict[str, str] | None = None,
) -> int:
    """POST the payload; the HTTP status when the receiver took it (2xx). WebhookError otherwise,
    with `retry` when trying again later may work. Without a secret it goes unsigned, for a chat
    app's own address, where the address is the secret."""
    host, target, host_header = await pinned(url)
    body = json.dumps(payload, default=str, ensure_ascii=False, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    sent = {
        **(headers or {}),
        "Host": host_header,
        "Content-Type": "application/json",
        "User-Agent": "Janus-Webhooks/1.0",
    }
    if secret is not None:
        sent["X-Janus-Delivery"] = delivery
        sent["X-Janus-Timestamp"] = timestamp
        sent["X-Janus-Signature"] = signature(secret, timestamp, body)
    try:
        async with httpx.AsyncClient(
            timeout=TIMEOUT, transport=TRANSPORT, follow_redirects=False
        ) as client:
            response = await client.post(
                target, content=body, headers=sent, extensions={"sni_hostname": host}
            )
    except httpx.TimeoutException as error:
        raise WebhookError(
            "webhook_timeout", f"{host} did not answer within 10 seconds.", retry=True
        ) from error
    except httpx.HTTPError as error:
        raise WebhookError(
            "webhook_unreachable", f"Janus could not connect to {host}.", retry=True
        ) from error
    status = response.status_code
    if 200 <= status < 300:
        return status
    if status == 429 or status >= 500:
        raise WebhookError(
            "webhook_http_error", f"{host} answered HTTP {status}.", retry=True, status=status
        )
    if 300 <= status < 400:
        raise WebhookError(
            "webhook_http_error",
            f"{host} answered HTTP {status} (a redirect, which Janus does not follow). "
            "Use the final address.",
            status=status,
        )
    raise WebhookError("webhook_http_error", f"{host} answered HTTP {status}.", status=status)
