"""Which of a person's other companies the current session may reach without a new sign-in.

A session is issued for one company (auth/service.py `issue_session`), after that company's
approved networks and single sign-on rule. The Portfolio reads and changes the person's other
companies from that one session, so it applies the rules a switch to each would meet: a session
signed in by one company's single sign-on reaches no other company, a company that requires
single sign-on admits only its Owners, and a company with approved networks only requests from
them. Read once per request, in one query, for every company of the person.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth import ip_allowlist
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.org.models import Tenant

Reason = Literal["sso_session", "sso_required", "network"]


@dataclass
class SignedIn:
    """How the request's session signed in, and (once read) the companies it may not reach."""

    user_id: int
    tenant_id: int
    via: str
    ip: str
    refused: dict[int, tuple[Reason, Any]] | None = field(default=None)


_current: ContextVar[SignedIn | None] = ContextVar("signed_in", default=None)


def signed_in(user_id: int, tenant_id: int, via: str, ip: str) -> None:
    """Called once a request's session is known (core/deps.py `current_actor`)."""
    _current.set(SignedIn(user_id, tenant_id, via, ip))


def current() -> SignedIn | None:
    return _current.get()


@contextmanager
def use(signed: SignedIn | None) -> Iterator[None]:
    """Applies a session's rules outside its request (the Portfolio's summary warm-up)."""
    token = _current.set(signed)
    try:
        yield
    finally:
        _current.reset(token)


def reauth_required() -> ApiError:
    return ApiError(
        "reauth_required",
        "You signed in with this company's single sign-on. To open another company, sign"
        " out and sign in with your Janus password.",
        403,
    )


async def _refused(db: AsyncSession, signed: SignedIn) -> dict[int, tuple[Reason, Any]]:
    if signed.refused is None:
        rows = await db.execute(
            text(
                "SELECT tenant_id, owner, password_allowed, networks_on, networks"
                " FROM app_my_sign_in_rules()"
            )
        )
        refused: dict[int, tuple[Reason, Any]] = {}
        for tenant_id, owner, password_allowed, networks_on, networks in rows.all():
            if tenant_id == signed.tenant_id:
                continue  # Its own company: checked as it was issued and on every request.
            if signed.via == "sso":
                refused[tenant_id] = ("sso_session", None)
            elif networks_on and not ip_allowlist.covers(networks, signed.ip):
                refused[tenant_id] = ("network", networks)
            elif not password_allowed and not owner:
                refused[tenant_id] = ("sso_required", None)
        signed.refused = refused
    return signed.refused


async def shut_out(db: AsyncSession, user_id: int) -> frozenset[int]:
    """The person's companies this request's session may not reach (none outside a request)."""
    signed = _current.get()
    if signed is None or signed.user_id != user_id:
        return frozenset()
    return frozenset(await _refused(db, signed))


async def check(db: AsyncSession, user_id: int, tenant_id: int) -> None:
    """Refuses, with the company's own reason, a company this session may not reach. Called with
    the context already in that company, so a refusal for its networks is recorded there."""
    signed = _current.get()
    if signed is None or signed.user_id != user_id:
        return
    found = (await _refused(db, signed)).get(tenant_id)
    if found is None:
        return
    reason, networks = found
    if reason == "sso_session":
        raise reauth_required()
    if reason == "network":
        # The refusal's audit line is committed (ip_allowlist.check), so first undo whatever the
        # request already changed: a change across companies is kept whole or not at all.
        await db.rollback()
        await set_context(db, user_id=user_id, tenant_id=tenant_id)
        ip_allowlist.check(
            db, enabled=True, entries=networks, tenant_id=tenant_id, user_id=user_id, ip=signed.ip
        )
    from janus_api.sso.service import sso_required_error

    name = await db.scalar(select(Tenant.name).where(Tenant.id == tenant_id))
    raise sso_required_error(name or "This company")
