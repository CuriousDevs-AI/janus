from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor, authenticate
from janus_api.core.db import transaction
from janus_api.core.errors import ApiError
from janus_api.org.service import PERMISSIONS

# Commit or roll back before an HTTP response is sent.
Db = Annotated[AsyncSession, Depends(transaction, scope="function")]
bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def request_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def request_device(request: Request) -> str:
    return request.headers.get("user-agent", "Unknown device")[:512]


# While a company requires two-step sign-in, someone without it may only read who they are, set
# it up, switch company or sign out (auth/two_step.py).
TWO_STEP_OPEN = ("/v1/me/two-step", "/v1/auth/logout", "/v1/me/switch-tenant")


async def current_actor(db: Db, credentials: Credentials, request: Request) -> Actor:
    if credentials is None:
        raise ApiError("unauthorized", "Sign in to continue.", 401)
    # A router dependency (business.access.workspace_on) may already have signed this request in.
    cached: Actor | None = getattr(request.state, "actor", None)
    actor = cached or await authenticate(db, credentials.credentials)
    request.state.actor = actor
    path = request.url.path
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
