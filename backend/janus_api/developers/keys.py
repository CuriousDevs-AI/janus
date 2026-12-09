"""Company API keys for the public REST API (/public/v1).

A key is a non-human principal for one company:

- Its secret (`janus_sk_...`) is shown once. Only its SHA-256 and the first characters (to tell
  keys apart on the page) are kept.
- It holds scopes: read or write for leads, deals, customers, tasks and quotes. A route asks for
  one scope; the key's CRM permissions are only those its scopes need, and never more than the
  person who made it (acts_for) holds today. When that person leaves the company the key stops
  working.
- It may expire, and may be revoked at any time; either refuses it at once.
- Requests are counted per key per minute (the same windowed counter as public forms) and
  refused over the limit with 429.
- Every audit row written while a key is at work is marked with the key, so the audit log shows
  "API key <name>" as who did it, not the person who made the key.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, cast

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import case, event, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session as OrmSession

from janus_api.audit.models import AuditLog
from janus_api.audit.service import record
from janus_api.auth import ip_allowlist
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.business.access import switched_off
from janus_api.core.config import get_settings
from janus_api.core.deps import request_ip
from janus_api.core.errors import ApiError
from janus_api.core.security import digest, now, random_token
from janus_api.core.tenancy import set_context
from janus_api.developers.models import DeveloperKey, DeveloperKeyWindow
from janus_api.org import service as org

Scope = Literal[
    "leads:read",
    "leads:write",
    "deals:read",
    "deals:write",
    "customers:read",
    "customers:write",
    "tasks:read",
    "tasks:write",
    "quotes:read",
    "quotes:write",
]
SCOPES: tuple[str, ...] = (
    "leads:read",
    "leads:write",
    "deals:read",
    "deals:write",
    "customers:read",
    "customers:write",
    "tasks:read",
    "tasks:write",
    "quotes:read",
    "quotes:write",
)
TOKEN = re.compile(r"janus_sk_[A-Za-z0-9_-]{43}")
# The CRM permissions each kind of scope needs (Janus keeps one permission set for all of CRM;
# the scope check on each route keeps a key to its own areas).
READ_PERMISSIONS = {"leads:read_own", "leads:read_team", "leads:read_all"}
WRITE_PERMISSIONS = {"leads:write", "leads:assign"}
MAX_KEYS = 50


def scope_permission(scope: str) -> str:
    """The permission a scope needs its maker to hold: what the CRM's own screens ask of them for
    reading (any area) or changing records."""
    return "leads:write" if scope.endswith(":write") else "leads:read_own"


def allowed_scopes(held: list[str] | set[str]) -> list[str]:
    """The scopes a person may put on a key: never more than they may do in the app."""
    return [scope for scope in SCOPES if scope_permission(scope) in held]


class KeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    scopes: list[Scope] = Field(min_length=1, max_length=len(SCOPES))
    expiresAt: datetime | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Give the key a name")
        return value

    @field_validator("expiresAt")
    @classmethod
    def future_expiry(cls, value: datetime | None) -> datetime | None:
        if value and (value.tzinfo is None or value <= now()):
            raise ValueError("Expiry must be a future time with a timezone")
        if value and value > now() + timedelta(days=3 * 365):
            raise ValueError("A key may last three years at most")
        return value


class KeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    status: Literal["active", "expired", "revoked"]
    actsFor: str
    expiresAt: datetime | None
    revokedAt: datetime | None
    lastUsedAt: datetime | None
    createdAt: datetime


class KeySecret(KeyOut):
    key: str


def _status(key: DeveloperKey) -> Literal["active", "expired", "revoked"]:
    if key.revoked_at is not None:
        return "revoked"
    if key.expires_at is not None and key.expires_at <= now():
        return "expired"
    return "active"


def key_out(key: DeveloperKey, acts_for: str) -> KeyOut:
    return KeyOut(
        id=str(key.id),
        name=key.name,
        prefix=key.prefix,
        scopes=sorted(key.scopes, key=SCOPES.index),
        status=_status(key),
        actsFor=acts_for,
        expiresAt=key.expires_at,
        revokedAt=key.revoked_at,
        lastUsedAt=key.last_used_at,
        createdAt=key.created_at,
    )


async def list_keys(db: AsyncSession, tenant_id: int) -> list[KeyOut]:
    rows = (
        await db.execute(
            select(DeveloperKey, User.name)
            .join(User, User.id == DeveloperKey.acts_for)
            .where(DeveloperKey.tenant_id == tenant_id)
            .order_by(DeveloperKey.revoked_at.is_not(None), DeveloperKey.id.desc())
            .limit(200)
        )
    ).all()
    return [key_out(key, name) for key, name in rows]


async def create_key(db: AsyncSession, actor: Actor, data: KeyCreate, ip: str) -> KeySecret:
    tenant_id = actor.session.tenant_id
    await org.lock_workspace(db, tenant_id, actor.user.id, "settings:manage")
    live = await db.scalar(
        select(func.count(DeveloperKey.id)).where(
            DeveloperKey.tenant_id == tenant_id, DeveloperKey.revoked_at.is_(None)
        )
    )
    allowed = allowed_scopes(actor.permissions)
    refused = [scope for scope in data.scopes if scope not in allowed]
    if refused:
        raise ApiError(
            "scope_not_allowed",
            "Your role does not let you do this in Janus, so a key you make cannot either: "
            + ", ".join(refused)
            + ".",
            403,
        )
    if int(live or 0) >= MAX_KEYS:
        raise ApiError(
            "too_many_keys",
            f"A company may have {MAX_KEYS} keys. Revoke one you no longer use.",
            422,
        )
    token = "janus_sk_" + random_token()
    key = DeveloperKey(
        tenant_id=tenant_id,
        name=data.name,
        key_hash=digest(token),
        prefix=token[:16],
        scopes=sorted(set(data.scopes), key=SCOPES.index),
        acts_for=actor.user.id,
        expires_at=data.expiresAt,
    )
    db.add(key)
    await db.flush()
    await db.refresh(key)
    record(
        db,
        "developer_key.created",
        tenant_id=tenant_id,
        user_id=actor.user.id,
        ip=ip,
        details={"key_id": key.id, "name": key.name, "scopes": ", ".join(key.scopes)},
    )
    return KeySecret(**key_out(key, actor.user.name).model_dump(), key=token)


async def revoke_key(db: AsyncSession, actor: Actor, key_id: int, ip: str) -> KeyOut:
    tenant_id = actor.session.tenant_id
    await org.lock_workspace(db, tenant_id, actor.user.id, "settings:manage")
    key = await db.scalar(
        select(DeveloperKey)
        .where(DeveloperKey.tenant_id == tenant_id, DeveloperKey.id == key_id)
        .with_for_update()
    )
    if key is None:
        raise ApiError("not_found", "API key not found.", 404)
    if key.revoked_at is None:
        key.revoked_at, key.revoked_by = now(), actor.user.id
        record(
            db,
            "developer_key.revoked",
            tenant_id=tenant_id,
            user_id=actor.user.id,
            ip=ip,
            details={"key_id": key.id, "name": key.name},
        )
    name = await db.scalar(select(User.name).where(User.id == key.acts_for))
    return key_out(key, name or "")


# --- Using a key ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class KeySession:
    """Stands where a person's sign-in session would: CRM code reads only `tenant_id` (and `id`)."""

    tenant_id: int
    id: int = 0


@dataclass
class KeyPrincipal:
    key_id: int
    name: str
    tenant_id: int
    scopes: frozenset[str]
    # What CRM code is called with: the key's company, the person it acts for, and only the
    # permissions its scopes need that this person still holds.
    actor: Actor
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"API key {self.name}"


def _invalid() -> ApiError:
    return ApiError("invalid_api_key", "Invalid, expired or revoked API key.", 401)


def bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not TOKEN.fullmatch(token):
        raise _invalid()
    return token


async def _rate_limit(db: AsyncSession, key: DeveloperKey) -> None:
    current = now().replace(second=0, microsecond=0)
    same_window = DeveloperKeyWindow.window_start == current
    count = await db.scalar(
        insert(DeveloperKeyWindow)
        .values(tenant_id=key.tenant_id, key_id=key.id, window_start=current, count=1)
        .on_conflict_do_update(
            index_elements=["key_id"],
            set_={
                "window_start": current,
                "count": case((same_window, DeveloperKeyWindow.count + 1), else_=1),
            },
        )
        .returning(DeveloperKeyWindow.count)
    )
    limit = get_settings().developer_api_per_minute
    if count is not None and count > limit:
        raise ApiError(
            "rate_limited",
            f"This key made more than {limit} requests this minute. Wait a minute and try again.",
            429,
            commit=True,
        )


def permissions_for(scopes: set[str] | frozenset[str], held: set[str]) -> list[str]:
    wanted: set[str] = set()
    if scopes:
        wanted |= READ_PERMISSIONS
    if any(scope.endswith(":write") for scope in scopes):
        wanted |= WRITE_PERMISSIONS
    return sorted(wanted & held)


def _stamp_audit(db: AsyncSession, principal: "KeyPrincipal") -> None:
    """Every audit row this request writes says the key did it (`who` shows "API key <name>").
    The row keeps the user id the database requires (the person the key acts for); the audit
    log names the key, not them."""

    def before_flush(session: OrmSession, _context: Any, _instances: Any) -> None:
        for obj in session.new:
            if isinstance(obj, AuditLog) and "api_key" not in (obj.details or {}):
                obj.details = {
                    **(obj.details or {}),
                    "api_key": principal.name,
                    "api_key_id": principal.key_id,
                }

    event.listen(db.sync_session, "before_flush", before_flush)


async def authenticate(db: AsyncSession, request: Request) -> KeyPrincipal:
    token = bearer(request)
    hashed = digest(token)
    tenant_id = await db.scalar(text("SELECT public.developer_key_tenant(:h)"), {"h": hashed})
    if tenant_id is None:
        raise _invalid()
    tenant_id = int(tenant_id)
    await set_context(db, tenant_id=tenant_id)
    key = await db.scalar(
        select(DeveloperKey).where(
            DeveloperKey.tenant_id == tenant_id, DeveloperKey.key_hash == hashed
        )
    )
    if key is None or _status(key) != "active":
        raise _invalid()
    await _rate_limit(db, key)
    await set_context(db, tenant_id=tenant_id, user_id=key.acts_for)
    # A key is held to the company's approved networks, as a signed-in person is.
    await ip_allowlist.check_company(db, tenant_id, key.acts_for, request_ip(request))
    try:
        member, role = await org.membership(db, key.acts_for, tenant_id)
    except ApiError as error:
        raise ApiError(
            "api_key_owner_left",
            "The person who made this key no longer works in this company. "
            "Ask an admin to make a new key.",
            401,
        ) from error
    user = await db.scalar(select(User).where(User.id == key.acts_for, User.deleted_at.is_(None)))
    if user is None:
        raise _invalid()
    if await switched_off(db, tenant_id, "crm_sales"):
        raise ApiError("workspace_off", "CRM & Sales is switched off for this company.", 403)
    if key.last_used_at is None or key.last_used_at < now() - timedelta(minutes=1):
        key.last_used_at = now()
    scopes = frozenset(key.scopes)
    permissions = permissions_for(scopes, set(org.permissions_of(member, role)))
    actor = Actor(user, cast(Any, KeySession(tenant_id)), role.name, permissions)
    principal = KeyPrincipal(key.id, key.name, tenant_id, scopes, actor)
    _stamp_audit(db, principal)
    request.state.api_key_id = key.id
    return principal
