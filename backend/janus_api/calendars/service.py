"""A person's own calendar: connect Google Calendar or Outlook, the ICS feed, and the hook that
asks the worker to mirror a Janus meeting or call into it.

Each person connects their own calendar from My account → Calendar; the row is theirs alone (every
query here filters on the signed-in person as well as the company). Tokens are encrypted with the
same keys as plugin credentials. Nothing pretends to work: without the platform's Google or
Microsoft app the connect button says it is waiting for approval, and the ICS feed is offered
instead, which works with any calendar today.
"""

import hashlib
import hmac
import json
import secrets
from collections.abc import Iterable
from datetime import datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.calendars import providers
from janus_api.calendars.models import CalendarBusy, CalendarConnection, CalendarFeed
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.plugins.providers import mail_oauth
from janus_api.plugins.providers.mail_oauth import Tokens

PUSHED_KINDS = ("call", "meeting")


# ── Schemas ──────────────────────────────────────────────────────────────────────────────────


class ProviderOut(BaseModel):
    provider: str
    name: str
    available: bool
    waiting: str | None = None


class ConnectionOut(BaseModel):
    provider: str
    name: str
    accountEmail: str
    status: str
    lastError: str
    lastSyncedAt: datetime | None
    busyCount: int


class FeedOut(BaseModel):
    active: bool
    createdAt: datetime | None = None
    lastUsedAt: datetime | None = None
    # Shown once, when the link is made: only its fingerprint is kept.
    url: str | None = None


class CalendarStatusOut(BaseModel):
    providers: list[ProviderOut]
    connection: ConnectionOut | None
    feed: FeedOut


class ConnectOut(BaseModel):
    url: str


class FinishIn(BaseModel):
    code: str = Field(min_length=1, max_length=4000)
    state: str = Field(min_length=1, max_length=1000)


# ── Tokens ───────────────────────────────────────────────────────────────────────────────────


def seal(tokens: Tokens) -> str:
    data = json.dumps({"access": tokens.access_token, "refresh": tokens.refresh_token})
    return cipher().encrypt(data.encode()).decode()


def unseal(value: str) -> dict[str, str]:
    data: dict[str, str] = json.loads(cipher().decrypt(value.encode()))
    return data


async def access_token(db: AsyncSession, conn: CalendarConnection) -> str:
    """A working access token, refreshed (and saved) when it is about to run out."""
    creds = unseal(conn.credentials_encrypted)
    if conn.access_expires_at and conn.access_expires_at > now() + timedelta(seconds=90):
        return creds["access"]
    tokens = await providers.refresh(conn.provider, creds.get("refresh", ""))
    conn.credentials_encrypted = seal(tokens)
    conn.access_expires_at = now() + timedelta(seconds=max(60, tokens.expires_in))
    await db.flush()
    return tokens.access_token


# ── Status, connect, disconnect ──────────────────────────────────────────────────────────────


async def mine(db: AsyncSession, tenant_id: int, user_id: int) -> CalendarConnection | None:
    row: CalendarConnection | None = await db.scalar(
        select(CalendarConnection).where(
            CalendarConnection.tenant_id == tenant_id, CalendarConnection.user_id == user_id
        )
    )
    return row


async def _feed_row(db: AsyncSession, tenant_id: int, user_id: int) -> CalendarFeed | None:
    row: CalendarFeed | None = await db.scalar(
        select(CalendarFeed).where(
            CalendarFeed.tenant_id == tenant_id,
            CalendarFeed.user_id == user_id,
            CalendarFeed.revoked_at.is_(None),
        )
    )
    return row


async def status(db: AsyncSession, actor: Actor) -> CalendarStatusOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    conn = await mine(db, tenant_id, user_id)
    connection = None
    if conn is not None:
        busy = await db.scalar(
            select(func.count())
            .select_from(CalendarBusy)
            .where(
                CalendarBusy.tenant_id == tenant_id,
                CalendarBusy.connection_id == conn.id,
                CalendarBusy.ends_at > now(),
            )
        )
        connection = ConnectionOut(
            provider=conn.provider,
            name=providers.NAMES[conn.provider],
            accountEmail=conn.account_email,
            status=conn.status,
            lastError=conn.last_error,
            lastSyncedAt=conn.last_synced_at,
            busyCount=int(busy or 0),
        )
    feed = await _feed_row(db, tenant_id, user_id)
    return CalendarStatusOut(
        providers=[
            ProviderOut(
                provider=p,
                name=providers.NAMES[p],
                available=providers.configured(p) is None,
                waiting=providers.configured(p),
            )
            for p in providers.PROVIDERS
        ],
        connection=connection,
        feed=FeedOut(
            active=feed is not None,
            createdAt=feed.created_at if feed else None,
            lastUsedAt=feed.last_used_at if feed else None,
        ),
    )


def _check_provider(provider: str) -> None:
    if provider not in providers.PROVIDERS:
        raise ApiError("not_found", "Unknown calendar provider.", 404)
    waiting = providers.configured(provider)
    if waiting:
        raise ApiError("provider_waiting", waiting, 409)


def start(actor: Actor, provider: str) -> ConnectOut:
    _check_provider(provider)
    state = mail_oauth.make_state(
        actor.session.tenant_id, actor.user.id, providers.STATE_NAMES[provider]
    )
    return ConnectOut(url=providers.authorize_url(provider, state))


async def finish(
    db: AsyncSession, actor: Actor, provider: str, data: FinishIn
) -> CalendarStatusOut:
    _check_provider(provider)
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    mail_oauth.read_state(data.state, tenant_id, user_id, providers.STATE_NAMES[provider])
    tokens = await providers.exchange(provider, data.code, data.state)
    if not tokens.refresh_token:
        raise ApiError(
            "oauth_failed",
            "The sign-in did not allow Janus to stay connected. Try again and allow access.",
            422,
        )
    email = await providers.whoami(provider, tokens.access_token)
    # One calendar per person: connecting another replaces the old one (its busy times and links
    # go with it; events Janus already put in the old calendar stay there).
    await db.execute(
        delete(CalendarConnection).where(
            CalendarConnection.tenant_id == tenant_id, CalendarConnection.user_id == user_id
        )
    )
    conn = CalendarConnection(
        tenant_id=tenant_id,
        user_id=user_id,
        provider=provider,
        account_email=email,
        credentials_encrypted=seal(tokens),
        access_expires_at=now() + timedelta(seconds=max(60, tokens.expires_in)),
        status="connected",
        next_sync_at=now(),
    )
    db.add(conn)
    await db.flush()
    # Upcoming meetings and calls go into the calendar straight away.
    await db.execute(
        text(
            "INSERT INTO calendar_jobs (tenant_id, activity_id)"
            " SELECT tenant_id, id FROM crm_activities"
            " WHERE tenant_id = :t AND assigned_to = :u AND deleted_at IS NULL"
            " AND kind IN ('call', 'meeting') AND due_at >= now() - interval '1 day'"
            " ORDER BY due_at LIMIT 500"
            " ON CONFLICT (tenant_id, activity_id) DO UPDATE"
            " SET requested_at = now(), available_at = now(), attempts = 0"
        ),
        {"t": tenant_id, "u": user_id},
    )
    record(
        db,
        "calendar.connected",
        user_id=user_id,
        tenant_id=tenant_id,
        details={"provider": provider},
    )
    return await status(db, actor)


async def disconnect(db: AsyncSession, actor: Actor) -> CalendarStatusOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    conn = await mine(db, tenant_id, user_id)
    if conn is not None:
        try:
            refresh_token = unseal(conn.credentials_encrypted).get("refresh", "")
        except Exception:
            refresh_token = ""
        await providers.revoke(conn.provider, refresh_token)
        provider = conn.provider
        await db.delete(conn)
        await db.flush()
        record(
            db,
            "calendar.disconnected",
            user_id=user_id,
            tenant_id=tenant_id,
            details={"provider": provider},
        )
    return await status(db, actor)


async def sync_now(db: AsyncSession, actor: Actor) -> CalendarStatusOut:
    conn = await mine(db, actor.session.tenant_id, actor.user.id)
    if conn is None:
        raise ApiError("not_connected", "Connect a calendar first.", 409)
    if conn.status == "reconnect":
        raise ApiError("oauth_reconnect", "Sign in to your calendar again first.", 409)
    conn.next_sync_at = now()
    conn.failures = 0
    await db.flush()
    return await status(db, actor)


# ── The hook: a meeting or call changed ──────────────────────────────────────────────────────


async def activity_changed(db: AsyncSession, tenant_id: int, ids: int | Iterable[int]) -> None:
    """Asks the worker to bring these activities' calendar events up to date. Cheap when nobody
    has a calendar connected: a job is added only for a meeting or call whose person has one, or
    for an activity that already has an event to change or remove."""
    wanted = [ids] if isinstance(ids, int) else sorted({int(i) for i in ids})
    if not wanted:
        return
    await db.execute(
        text(
            "INSERT INTO calendar_jobs (tenant_id, activity_id)"
            " SELECT a.tenant_id, a.id FROM crm_activities a"
            " WHERE a.tenant_id = :t AND a.id = ANY(CAST(:ids AS bigint[]))"
            " AND ((a.kind IN ('call', 'meeting') AND EXISTS ("
            "   SELECT 1 FROM calendar_connections c WHERE c.tenant_id = a.tenant_id"
            "   AND c.user_id = a.assigned_to AND c.status = 'connected'))"
            "  OR EXISTS (SELECT 1 FROM calendar_event_links l"
            "   WHERE l.tenant_id = a.tenant_id AND l.activity_id = a.id))"
            " ON CONFLICT (tenant_id, activity_id) DO UPDATE"
            " SET requested_at = now(), available_at = now(), attempts = 0"
        ),
        {"t": tenant_id, "ids": wanted},
    )


async def role_access_changed(db: AsyncSession, tenant_id: int, role_id: int) -> None:
    """Asks the worker to push again the calendar events of everyone with this role: what their
    role hides changed, so the text of an event already in their calendar may have too."""
    await db.execute(
        text(
            "INSERT INTO calendar_jobs (tenant_id, activity_id)"
            " SELECT l.tenant_id, l.activity_id FROM calendar_event_links l"
            " JOIN calendar_connections c ON c.tenant_id = l.tenant_id AND c.id = l.connection_id"
            " JOIN memberships m ON m.tenant_id = c.tenant_id AND m.user_id = c.user_id"
            " WHERE l.tenant_id = :t AND m.role_id = :r"
            " ON CONFLICT (tenant_id, activity_id) DO UPDATE"
            " SET requested_at = now(), available_at = now(), attempts = 0"
        ),
        {"t": tenant_id, "r": role_id},
    )


# ── The ICS feed ─────────────────────────────────────────────────────────────────────────────


def _sign(nonce: str) -> str:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    mac = hmac.new(secret, f"janus-calendar-feed:{nonce}".encode(), hashlib.sha256)
    return mac.hexdigest()[:16]


def feed_token_hash(token: str) -> str | None:
    """The stored fingerprint of a well-formed, Janus-signed feed token; None otherwise."""
    nonce, _, signature = token.partition("-")
    if not (20 <= len(nonce) <= 64) or not hmac.compare_digest(signature, _sign(nonce)):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


def feed_url(token: str) -> str:
    return f"{get_settings().frontend_url.rstrip('/')}/cal/{token}.ics"


async def make_feed(db: AsyncSession, actor: Actor) -> FeedOut:
    """A new secret link; any older one stops working."""
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    old = await _feed_row(db, tenant_id, user_id)
    if old is not None:
        old.revoked_at = now()
        await db.flush()
    nonce = secrets.token_hex(16)
    token = f"{nonce}-{_sign(nonce)}"
    row = CalendarFeed(
        tenant_id=tenant_id, user_id=user_id, token_hash=hashlib.sha256(token.encode()).hexdigest()
    )
    db.add(row)
    await db.flush()
    record(db, "calendar.feed_created", user_id=user_id, tenant_id=tenant_id)
    return FeedOut(active=True, createdAt=now(), url=feed_url(token))


async def revoke_feed(db: AsyncSession, actor: Actor) -> FeedOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    old = await _feed_row(db, tenant_id, user_id)
    if old is not None:
        old.revoked_at = now()
        await db.flush()
        record(db, "calendar.feed_revoked", user_id=user_id, tenant_id=tenant_id)
    return FeedOut(active=False)
