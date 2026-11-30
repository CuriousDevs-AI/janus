"""A call's recording, from the telephony provider into Janus's file store.

- Filed as the call is logged (plugins/calls.py): one row per call activity. A provider that gives
  only a file name (MyOperator) is "no_link": Janus says the provider gives no link to fetch.
- Fetched by the worker from the provider's link, only over https and only from the public
  internet: the host is looked up and refused when any address is private or local, and the
  request goes to the address that was checked (business/webhooks.py), so a link cannot reach
  inside the network. Redirects (Exotel's links lead to its storage) are followed by hand, three
  at most, each checked the same way.
- Sign-in: Exotel's recordings need the account's API key and token (HTTP Basic), Smartflo's its
  API token; they are sent only to that provider's own hosts, never to a host a redirect names.
- At most 50 MB. A sign-in page or a web page instead of audio is "not reachable".
"""

import json
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.business import webhooks
from janus_api.callintel.models import CallRecording
from janus_api.core.security import cipher

MAX_BYTES = 50 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = httpx.Timeout(60.0, connect=10.0)
# Tests set a MockTransport here (and webhooks.RESOLVE to a fake lookup).
TRANSPORT: httpx.AsyncBaseTransport | None = None
NO_LINK = "{provider} gives only the recording's file name, not a link Janus can open."
# Hosts that may be given the provider's sign-in, per provider.
AUTH_HOSTS = {"exotel": ("exotel.com", "exotel.in"), "tata_tele": ("tatateleservices.com",)}
AUDIO_TYPES = ("audio/", "video/", "application/octet-stream", "binary/octet-stream")


async def enqueue(
    db: AsyncSession,
    *,
    tenant_id: int,
    activity_id: int,
    call: dict[str, object],
    provider: str,
    provider_name: str,
    contact_id: int | None,
    lead_id: int | None,
    agent_id: int | None,
    plugin_connection_id: int | None,
) -> None:
    """Files a call's recording for the worker (or says why it cannot be fetched)."""
    url = str(call.get("recording_url") or "") or None
    ref = str(call.get("recording_ref") or "")[:500] or None
    if not url and not ref:
        return
    duration = call.get("duration")
    answered = call.get("answered")
    await db.execute(
        insert(CallRecording)
        .values(
            tenant_id=tenant_id,
            activity_id=activity_id,
            contact_id=contact_id,
            lead_id=lead_id,
            agent_id=agent_id,
            plugin_connection_id=plugin_connection_id,
            provider=provider,
            source="telephony",
            direction=str(call.get("direction") or "") or None,
            answered=answered if isinstance(answered, bool) else None,
            call_seconds=duration if isinstance(duration, int) else None,
            source_url=url,
            source_ref=ref,
            status="waiting" if url else "no_link",
            reason=None if url else NO_LINK.format(provider=provider_name),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "activity_id"])
    )


class FetchError(Exception):
    def __init__(self, status: str, reason: str, *, retry: bool = False) -> None:
        super().__init__(reason)
        self.status, self.reason, self.retry = status, reason, retry


@dataclass
class Fetched:
    data: bytes
    mime: str


async def provider_auth(
    db: AsyncSession, row: CallRecording
) -> tuple[httpx.Auth | None, dict[str, str]]:
    """The provider's sign-in for its own recording links, from the plugin connection."""
    from janus_api.plugins.models import PluginConnection

    if row.plugin_connection_id is None or row.provider not in AUTH_HOSTS:
        return None, {}
    plugin = await db.scalar(
        select(PluginConnection).where(
            PluginConnection.tenant_id == row.tenant_id,
            PluginConnection.id == row.plugin_connection_id,
        )
    )
    if plugin is None or not plugin.credentials_encrypted:
        return None, {}
    try:
        keys = dict(json.loads(cipher().decrypt(plugin.credentials_encrypted.encode())))
    except (InvalidToken, ValueError):
        return None, {}
    if row.provider == "exotel" and keys.get("api_key") and keys.get("api_token"):
        return httpx.BasicAuth(str(keys["api_key"]), str(keys["api_token"])), {}
    if row.provider == "tata_tele" and keys.get("api_token"):
        return None, {"Authorization": f"Bearer {keys['api_token']}"}
    return None, {}


def _owns(provider: str, host: str) -> bool:
    return any(host == h or host.endswith("." + h) for h in AUTH_HOSTS.get(provider, ()))


async def fetch(
    url: str, provider: str, auth: httpx.Auth | None, headers: dict[str, str]
) -> Fetched:
    """The recording's bytes, or FetchError with the status to show and the reason."""
    current = url.strip()
    for _ in range(MAX_REDIRECTS + 1):
        try:
            host, address, port = await webhooks.checked_address(current)
        except webhooks.WebhookError as error:
            if error.retry:
                raise FetchError("waiting", f"{error.message}", retry=True) from error
            raise FetchError(
                "unreachable", "The recording link is not on the public internet."
            ) from error
        parts = urlsplit(current)
        shown = f"[{address}]" if ":" in address else address
        target = urlunsplit(("https", f"{shown}:{port}", parts.path or "/", parts.query, ""))
        signed = _owns(provider, host)
        sent = {
            **(headers if signed else {}),
            "Host": host if port == 443 else f"{host}:{port}",
            "User-Agent": "Janus-Calls/1.0",
            "Accept": "audio/*, application/octet-stream;q=0.8",
        }
        try:
            async with (
                httpx.AsyncClient(
                    timeout=TIMEOUT, transport=TRANSPORT, follow_redirects=False, trust_env=False
                ) as client,
                client.stream(
                    "GET",
                    target,
                    headers=sent,
                    auth=auth if signed and auth is not None else None,
                    extensions={"sni_hostname": host},
                ) as response,
            ):
                status = response.status_code
                if status in (301, 302, 303, 307, 308):
                    location = response.headers.get("location", "")
                    if not location:
                        raise FetchError("unreachable", f"{host} answered a redirect with no link.")
                    current = urljoin(current, location)
                    continue
                if status in (401, 403):
                    raise FetchError(
                        "unreachable",
                        f"{host} refused to give the recording (it needs a sign-in Janus does "
                        "not have). For Exotel, add your API key and token to the account in "
                        "Plugins.",
                    )
                if status in (404, 410):
                    raise FetchError("unreachable", f"{host} no longer has this recording.")
                if status == 429 or status >= 500:
                    raise FetchError("waiting", f"{host} answered HTTP {status}.", retry=True)
                if status != 200:
                    raise FetchError("unreachable", f"{host} answered HTTP {status}.")
                mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if mime and not mime.startswith(AUDIO_TYPES):
                    raise FetchError(
                        "unreachable",
                        f"{host} sent a web page, not audio (often a sign-in page).",
                    )
                size = int(response.headers.get("content-length") or 0)
                if size > MAX_BYTES:
                    raise FetchError("failed", "The recording is larger than 50 MB.")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > MAX_BYTES:
                        raise FetchError("failed", "The recording is larger than 50 MB.")
                if not data:
                    raise FetchError("unreachable", f"{host} sent an empty file.")
                return Fetched(bytes(data), mime or "audio/mpeg")
        except httpx.TimeoutException as error:
            raise FetchError("waiting", f"{host} did not answer in time.", retry=True) from error
        except httpx.HTTPError as error:
            raise FetchError(
                "waiting", f"Janus could not connect to {host}.", retry=True
            ) from error
    raise FetchError("unreachable", "The recording link redirected too many times.")
