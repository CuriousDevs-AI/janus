import ipaddress
from collections.abc import Callable, Coroutine
from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth import reach
from janus_api.auth.service import Actor, authenticate
from janus_api.core.config import get_settings
from janus_api.core.db import transaction
from janus_api.core.errors import ApiError
from janus_api.org.service import PERMISSIONS

# Commit or roll back before an HTTP response is sent.
Db = Annotated[AsyncSession, Depends(transaction, scope="function")]
bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


CLIENT_IP_HEADER = "x-janus-client-ip"


@lru_cache(maxsize=8)
def _proxy_ranges(entries: tuple[str, ...]) -> tuple[IPNetwork, ...]:
    return tuple(ipaddress.ip_network(entry, strict=False) for entry in entries)


def _address(value: str) -> IPAddress | None:
    try:
        address = ipaddress.ip_address(value.strip().split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def client_address(request: Request) -> tuple[str, bool]:
    """The address a request came from, and whether a trusted proxy named it. The direct peer is
    the answer unless that peer is one of JANUS_TRUSTED_PROXIES and it sent X-Janus-Client-IP;
    with no trusted proxies (the default) no header a client sends is believed."""
    peer = request.client.host if request.client else "unknown"
    ranges = _proxy_ranges(tuple(get_settings().trusted_proxies))
    peer_address = _address(peer)
    if ranges and peer_address is not None and any(peer_address in net for net in ranges):
        named = _address(request.headers.get(CLIENT_IP_HEADER, "")[:64])
        if named is not None:
            return str(named), True
    return (str(peer_address) if peer_address is not None else peer), False


def request_ip(request: Request) -> str:
    return client_address(request)[0]


def visitor_ip(request: Request) -> str | None:
    """The visitor's own address, for a per-visitor limit on a public form, or None when it is not
    known: relayed by the web app (or another proxy) that is not a trusted proxy, every visitor
    arrives from the proxy's own private address, and counting that would refuse them all."""
    ip, named = client_address(request)
    address = _address(ip)
    return ip if named or (address is not None and address.is_global) else None


def request_device(request: Request) -> str:
    return request.headers.get("user-agent", "Unknown device")[:512]


# While a company requires two-step sign-in, someone without it may only read who they are, set
# it up, switch company or sign out (auth/two_step.py).
TWO_STEP_OPEN = ("/v1/me/two-step", "/v1/auth/logout", "/v1/me/switch-tenant")
NETWORK_OPEN = ("/v1/auth/logout", "/v1/me/switch-tenant")


async def current_actor(db: Db, credentials: Credentials, request: Request) -> Actor:
    if credentials is None:
        raise ApiError("unauthorized", "Sign in to continue.", 401)
    # A router dependency (business.access.workspace_on) may already have signed this request in.
    cached: Actor | None = getattr(request.state, "actor", None)
    path = request.url.path
    # Outside the company's approved networks someone may still sign out, or switch to another
    # company (whose own networks are checked as the new session is issued).
    ip = None if path.startswith(NETWORK_OPEN) else request_ip(request)
    actor = cached or await authenticate(db, credentials.credentials, ip)
    request.state.actor = actor
    reach.signed_in(actor.user.id, actor.session.tenant_id, actor.session.via, request_ip(request))
    if actor.two_step_missing and not (
        (path == "/v1/me" and request.method == "GET") or path.startswith(TWO_STEP_OPEN)
    ):
        raise ApiError(
            "two_step_required",
            "Your company asks everyone to use two-step sign-in. Set it up to carry on.",
            403,
        )
    return actor


CurrentActor = Annotated[Actor, Depends(current_actor)]


def require(permission: str) -> Callable[..., Coroutine[Any, Any, Actor]]:
    if permission not in PERMISSIONS:
        raise ValueError(f"Unknown permission: {permission}")

    async def check(actor: CurrentActor) -> Actor:
        if permission not in actor.permissions:
            raise ApiError("forbidden", "You do not have permission for this action.", 403)
        if permission in {"members:manage", "sources:manage"} and not actor.user.email_verified_at:
            raise ApiError("email_unverified", "Verify your email before this action.", 403)
        return actor

    return check


def require_any(*permissions: str) -> Callable[..., Coroutine[Any, Any, Actor]]:
    """Allows a person holding at least one of these permissions."""
    unknown = set(permissions) - PERMISSIONS
    if unknown:
        raise ValueError(f"Unknown permission: {sorted(unknown)}")

    async def check(actor: CurrentActor) -> Actor:
        if not set(permissions) & set(actor.permissions):
            raise ApiError("forbidden", "You do not have permission for this action.", 403)
        return actor

    return check


async def same_session(
    actor: CurrentActor,
    company: Annotated[int | None, Query()] = None,
    person: Annotated[int | None, Query()] = None,
) -> None:
    """Refuses a page opened for another company or person than this session's: all tabs of a
    browser share the session, so another tab may have moved it since. A page from before this
    says neither, and is served as it always was."""
    if company not in (None, actor.session.tenant_id) or person not in (None, actor.user.id):
        raise ApiError(
            "session_moved",
            "This browser is now signed in to another company or account. Reload the page.",
            409,
        )
