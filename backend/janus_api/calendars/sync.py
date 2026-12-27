"""The worker's side of calendar sync (lane "calendars").

push_once: Janus → calendar. A job per changed meeting or call (calendars/service.py asks for it);
the event is made in the calendar of the person it is assigned to, changed when the time, title or
customer changes, moved when it is reassigned, and removed when the activity is deleted or stops
being a timed meeting or call. Each claim counts an attempt and pushes the job back (2, 4, 8...
minutes, at most 6 hours), so a provider that is down is retried, never in a tight loop.

sync_once: calendar → Janus. One connection at a time, every 5 minutes: busy times read
incrementally (Google sync token, Microsoft delta link) into calendar_busy for booking pages.
Failures back off (5, 10, 20... minutes, at most 6 hours); a withdrawn sign-in stops the sync and
asks the person to sign in again in My account → Calendar.
"""

import hashlib
import json
import logging
from datetime import timedelta

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.calendars import ics, providers
from janus_api.calendars.models import CalendarBusy, CalendarConnection, CalendarEventLink
from janus_api.calendars.service import PUSHED_KINDS, access_token
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm.field_security import hidden_for
from janus_api.crm.models import Activity, Contact
from janus_api.org.models import Tenant
from janus_api.plugins.providers.mail_oauth import RetryLater, SignInExpired

log = logging.getLogger("janus")

BATCH = 20
MAX_ATTEMPTS = 8
SYNC_EVERY = timedelta(minutes=5)
MAX_BACKOFF_MINUTES = 360
# Microsoft's delta window is fixed when a round starts; a new round starts before it runs short.
WINDOW_RENEW = timedelta(days=60)
KIND = {"call": "Call", "meeting": "Meeting"}
DEFAULT_MINUTES = 30


def _backoff(failures: int) -> timedelta:
    return timedelta(minutes=min(MAX_BACKOFF_MINUTES, 5 * 2 ** max(0, failures - 1)))


async def _event(
    db: AsyncSession, activity: Activity, conn_id: int, hidden: frozenset[str]
) -> providers.EventData:
    """The event as its person reads the activity in Janus (`ics.as_read`), so a change of what
    their role hides changes the event's hash and its next push rewrites it."""
    assert activity.due_at is not None
    name = None
    phone = None
    if activity.contact_id is not None:
        row = (
            await db.execute(
                select(Contact.name, Contact.phone_e164).where(
                    Contact.tenant_id == activity.tenant_id, Contact.id == activity.contact_id
                )
            )
        ).first()
        if row is not None:
            name, phone = row
    if "phone" in hidden:
        phone = None
    subject, description, location, customer = ics.as_read(activity, name, hidden)
    tenant = await db.get(Tenant, activity.tenant_id)
    tz = (tenant.timezone if tenant else None) or "Asia/Kolkata"
    title = f"{KIND.get(activity.kind, 'Meeting')}: {subject or 'Untitled'}"
    if customer:
        title += f" – {customer}"
    lines = [description.strip()] if description.strip() else []
    if customer:
        lines.append(f"Customer: {customer}{' · ' + phone if phone else ''}")
    lines.append(f"Open in Janus: {ics.link_for(activity)}")
    minutes = (activity.duration_seconds or DEFAULT_MINUTES * 60) // 60
    minutes = max(5, min(minutes, 24 * 60))
    return providers.EventData(
        key=providers.event_key(activity.tenant_id, activity.id, conn_id),
        summary=title[:250],
        description="\n".join(lines)[:8000],
        location=location,
        start=activity.due_at,
        end=activity.due_at + timedelta(minutes=minutes),
        all_day=activity.all_day,
        timezone=tz,
        activity_id=activity.id,
    )


def _hash(event: providers.EventData) -> str:
    data = [
        event.summary,
        event.description,
        event.location,
        event.start.isoformat(),
        event.end.isoformat(),
        event.all_day,
    ]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


async def _reconnect(db: AsyncSession, conn: CalendarConnection, error: ApiError) -> None:
    conn.status = "reconnect"
    conn.last_error = error.message[:300]
    await db.flush()


async def push_activity(
    db: AsyncSession, tenant_id: int, activity_id: int, hidden: dict[int, frozenset[str]]
) -> None:
    """Brings one activity's calendar event in line with Janus (runs under the company's RLS).
    `hidden` keeps each person's hidden fields for the batch, read once per person."""
    activity = await db.scalar(
        select(Activity).where(Activity.tenant_id == tenant_id, Activity.id == activity_id)
    )
    target: CalendarConnection | None = None
    if (
        activity is not None
        and activity.deleted_at is None
        and activity.kind in PUSHED_KINDS
        and activity.due_at is not None
        and activity.assigned_to is not None
    ):
        target = await db.scalar(
            select(CalendarConnection).where(
                CalendarConnection.tenant_id == tenant_id,
                CalendarConnection.user_id == activity.assigned_to,
                CalendarConnection.status == "connected",
            )
        )
    links = (
        await db.scalars(
            select(CalendarEventLink).where(
                CalendarEventLink.tenant_id == tenant_id,
                CalendarEventLink.activity_id == activity_id,
            )
        )
    ).all()
    for link in links:
        if target is not None and link.connection_id == target.id:
            continue
        old = await db.get(CalendarConnection, link.connection_id)
        if old is not None and old.status == "connected":
            try:
                access = await access_token(db, old)
                await providers.delete_event(old.provider, access, link.external_id)
            except SignInExpired as error:
                await _reconnect(db, old, error)
        await db.delete(link)
    await db.flush()
    if target is None or activity is None:
        return
    current = next((x for x in links if x.connection_id == target.id), None)
    if target.user_id not in hidden:
        hidden[target.user_id] = await hidden_for(db, tenant_id, target.user_id)
    event = await _event(db, activity, target.id, hidden[target.user_id])
    digest = _hash(event)
    if current is not None and current.synced_hash == digest:
        return
    try:
        access = await access_token(db, target)
        external = await providers.upsert_event(
            target.provider, access, current.external_id if current else None, event
        )
    except SignInExpired as error:
        await _reconnect(db, target, error)
        return
    if current is None:
        db.add(
            CalendarEventLink(
                tenant_id=tenant_id,
                activity_id=activity_id,
                connection_id=target.id,
                external_id=external,
                synced_hash=digest,
            )
        )
    else:
        current.external_id, current.synced_hash, current.synced_at = external, digest, now()
    await db.flush()


async def push_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Does one batch of due calendar pushes; False when none is due."""
    async with factory() as db, db.begin():
        claimed = (
            await db.execute(text("SELECT * FROM public.claim_calendar_jobs(:n)"), {"n": BATCH})
        ).all()
    if not claimed:
        return False
    tenant_id = int(claimed[0].tenant_id)
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        hidden: dict[int, frozenset[str]] = {}
        for job in claimed:
            done = job.attempts > MAX_ATTEMPTS
            problem = ""
            if not done:
                try:
                    async with db.begin_nested():
                        await push_activity(db, tenant_id, int(job.activity_id), hidden)
                    done = True
                except RetryLater as error:
                    await db.execute(
                        text(
                            "UPDATE calendar_jobs SET available_at = now() + make_interval("
                            "secs => :s) WHERE id = :id"
                        ),
                        {"s": error.seconds, "id": job.id},
                    )
                    problem = "The calendar asked Janus to wait."
                except Exception as error:
                    problem = (error.message if isinstance(error, ApiError) else "")[:200]
                    log.warning(
                        json.dumps(
                            {
                                "event": "calendar_push_failed",
                                "tenant_id": tenant_id,
                                "attempt": job.attempts,
                                "exception_type": type(error).__name__,
                            }
                        )
                    )
            if done:
                await db.execute(
                    text("DELETE FROM calendar_jobs WHERE id = :id AND requested_at = :r"),
                    {"id": job.id, "r": job.requested_at},
                )
            else:
                await db.execute(
                    text("UPDATE calendar_jobs SET last_error = :e WHERE id = :id"),
                    {"e": problem or "Will try again.", "id": job.id},
                )
    return True


async def _apply(db: AsyncSession, conn: CalendarConnection, pulled: providers.Pulled) -> None:
    ours = set(
        (
            await db.scalars(
                select(CalendarEventLink.external_id).where(
                    CalendarEventLink.tenant_id == conn.tenant_id,
                    CalendarEventLink.connection_id == conn.id,
                )
            )
        ).all()
    )
    for change in pulled.changes:
        if change.starts_at is None or change.ends_at is None or change.external_id in ours:
            # Gone, free, or one of Janus's own events (already counted as a Janus activity).
            await db.execute(
                delete(CalendarBusy).where(
                    CalendarBusy.tenant_id == conn.tenant_id,
                    CalendarBusy.connection_id == conn.id,
                    CalendarBusy.external_id == change.external_id,
                )
            )
            continue
        await db.execute(
            insert(CalendarBusy)
            .values(
                tenant_id=conn.tenant_id,
                connection_id=conn.id,
                external_id=change.external_id,
                starts_at=change.starts_at,
                ends_at=change.ends_at,
            )
            .on_conflict_do_update(
                constraint="uq_calendar_busy_event",
                set_={"starts_at": change.starts_at, "ends_at": change.ends_at},
            )
        )


async def _clear(db: AsyncSession, conn: CalendarConnection) -> None:
    await db.execute(
        delete(CalendarBusy).where(
            CalendarBusy.tenant_id == conn.tenant_id, CalendarBusy.connection_id == conn.id
        )
    )
    conn.sync_cursor = None
    conn.sync_window_end = None


async def sync_connection(db: AsyncSession, conn: CalendarConnection) -> None:
    """Reads the calendar's changes into busy times and schedules the next read."""
    tenant = await db.get(Tenant, conn.tenant_id)
    tz = (tenant.timezone if tenant else None) or "Asia/Kolkata"
    ts = now()
    try:
        access = await access_token(db, conn)
        if conn.sync_window_end is not None and conn.sync_window_end < ts + WINDOW_RENEW:
            await _clear(db, conn)
        try:
            pulled = await providers.pull(conn.provider, access, conn.sync_cursor, ts, tz)
        except providers.CursorGone:
            await _clear(db, conn)
            pulled = await providers.pull(conn.provider, access, None, ts, tz)
        await _apply(db, conn, pulled)
        conn.sync_cursor = pulled.cursor
        if pulled.window_end is not None:
            conn.sync_window_end = pulled.window_end
        conn.last_synced_at, conn.failures, conn.last_error = ts, 0, ""
        conn.next_sync_at = ts + SYNC_EVERY
        # Busy times that are over are no use to anyone.
        await db.execute(
            delete(CalendarBusy).where(
                CalendarBusy.tenant_id == conn.tenant_id,
                CalendarBusy.connection_id == conn.id,
                CalendarBusy.ends_at < ts - timedelta(days=2),
            )
        )
    except SignInExpired as error:
        await _reconnect(db, conn, error)
    except RetryLater as error:
        conn.next_sync_at = ts + timedelta(seconds=error.seconds)
        conn.last_error = "The calendar asked Janus to wait; reading again shortly."
    except ApiError as error:
        conn.failures = (conn.failures or 0) + 1
        conn.last_error = error.message[:300]
        conn.next_sync_at = ts + _backoff(conn.failures)
    await db.flush()


async def sync_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Reads one due calendar; False when none is due."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_calendar_sync()"))).first()
    if claim is None:
        return False
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=int(claim.tenant_id))
        conn = await db.get(CalendarConnection, int(claim.id))
        if conn is not None:
            try:
                async with db.begin_nested():
                    await sync_connection(db, conn)
            except Exception as error:
                conn.failures = (conn.failures or 0) + 1
                conn.last_error = "Janus could not read the calendar; trying again later."
                conn.next_sync_at = now() + _backoff(conn.failures)
                log.warning(
                    json.dumps(
                        {
                            "event": "calendar_sync_failed",
                            "tenant_id": int(claim.tenant_id),
                            "exception_type": type(error).__name__,
                        }
                    )
                )
    return True
