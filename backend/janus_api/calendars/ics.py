"""A person's Janus to-dos, meetings and calls as an iCalendar feed (RFC 5545), read by Google
Calendar, Outlook or Apple Calendar from a secret link. No sign-in to any provider is needed, so it
works today; calendars refresh such a feed every few hours, on their own schedule.

The link's token is Janus-signed and only its sha256 is stored; calendar_feed_owner() finds the
person and company, then every query runs under that company's row-level security.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.calendars.service import feed_token_hash
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm.field_security import hidden_for, scrub_text, task_text
from janus_api.crm.models import Activity, Contact
from janus_api.org.models import Tenant

KIND = {"call": "Call", "meeting": "Meeting", "email": "Email", "task": "To-do"}
DEFAULT_MINUTES = 30
_NOT_FOUND = ("feed_not_found", "This calendar link is not valid or was turned off.", 404)


def _escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Lines longer than 75 octets are folded (RFC 5545 section 3.1)."""
    raw = line.encode()
    if len(raw) <= 75:
        return line
    parts: list[str] = []
    chunk = b""
    for ch in line:
        encoded = ch.encode()
        if len(chunk) + len(encoded) > (75 if not parts else 74):
            parts.append(chunk.decode())
            chunk = b""
        chunk += encoded
    parts.append(chunk.decode())
    return "\r\n ".join(parts)


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def link_for(activity: Activity) -> str:
    base = get_settings().frontend_url.rstrip("/")
    if activity.deal_id:
        return f"{base}/deals/{activity.deal_id}"
    if activity.lead_id:
        return f"{base}/leads/{activity.lead_id}"
    if activity.contact_id:
        return f"{base}/customers/{activity.contact_id}"
    return f"{base}/activities?open={activity.id}"


def as_read(
    activity: Activity, customer: str | None, hidden: frozenset[str]
) -> tuple[str, str, str, str | None]:
    """An activity's subject, description, location and customer as the person it is for reads
    them in Janus (`task_text`, then `scrub_text` as on every screen of theirs): a feed or a synced
    event is one more of their screens, made outside their request."""
    subject, description = task_text(activity, hidden)
    return (
        scrub_text(subject or "", hidden),
        scrub_text(description or "", hidden),
        scrub_text(activity.location or "", hidden),
        scrub_text(customer, hidden) if customer else customer,
    )


def render(
    activities: list[tuple[Activity, str | None]],
    tz: str,
    company: str,
    hidden: frozenset[str],
) -> str:
    stamp = _utc(now())
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Janus//Calendar feed//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(f'Janus – {company}' if company else 'Janus')}",
        f"X-WR-TIMEZONE:{tz}",
        "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    zone = ZoneInfo(tz)
    for activity, name in activities:
        assert activity.due_at is not None
        subject, description, location, customer = as_read(activity, name, hidden)
        title = f"{KIND.get(activity.kind, 'To-do')}: {subject or 'Untitled'}"
        if customer:
            title += f" – {customer}"
        details = [description.strip()] if description.strip() else []
        details.append(f"Open in Janus: {link_for(activity)}")
        lines += [
            "BEGIN:VEVENT",
            f"UID:activity-{activity.id}-{activity.tenant_id}@janus",
            f"DTSTAMP:{stamp}",
        ]
        if activity.all_day:
            day = activity.due_at.astimezone(zone).date()
            lines += [
                f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
                f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}",
                "TRANSP:TRANSPARENT",
            ]
        else:
            minutes = (activity.duration_seconds or DEFAULT_MINUTES * 60) // 60
            minutes = max(5, min(minutes, 24 * 60))
            lines += [
                f"DTSTART:{_utc(activity.due_at)}",
                f"DTEND:{_utc(activity.due_at + timedelta(minutes=minutes))}",
            ]
        lines += [
            f"SUMMARY:{_escape(title)}",
            f"DESCRIPTION:{_escape(chr(10).join(details))}",
            f"URL:{link_for(activity)}",
            "STATUS:CONFIRMED",
        ]
        if location:
            lines.append(f"LOCATION:{_escape(location)}")
        if activity.completed_at is not None:
            lines.append("X-JANUS-DONE:TRUE")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


async def feed(db: AsyncSession, token: str) -> str:
    hashed = feed_token_hash(token)
    if hashed is None:
        raise ApiError(*_NOT_FOUND)
    owner = (await db.execute(text("SELECT * FROM calendar_feed_owner(:h)"), {"h": hashed})).first()
    if owner is None:
        raise ApiError(*_NOT_FOUND)
    tenant_id, user_id = int(owner.tenant_id), int(owner.user_id)
    await set_context(db, tenant_id=tenant_id, user_id=user_id)
    await db.execute(
        text(
            "UPDATE calendar_feeds SET last_used_at = now() WHERE token_hash = :h"
            " AND (last_used_at IS NULL OR last_used_at < now() - interval '10 minutes')"
        ),
        {"h": hashed},
    )
    tenant = await db.get(Tenant, tenant_id)
    tz = (tenant.timezone if tenant else None) or "Asia/Kolkata"
    company = (tenant.display_name or tenant.name) if tenant else ""
    rows = (
        await db.execute(
            select(Activity, Contact.name)
            .outerjoin(
                Contact,
                (Contact.tenant_id == Activity.tenant_id) & (Contact.id == Activity.contact_id),
            )
            .where(
                Activity.tenant_id == tenant_id,
                Activity.assigned_to == user_id,
                Activity.deleted_at.is_(None),
                Activity.kind != "note",
                Activity.due_at.is_not(None),
                Activity.due_at >= now() - timedelta(days=30),
                Activity.due_at <= now() + timedelta(days=180),
            )
            .order_by(Activity.due_at)
            .limit(2000)
        )
    ).all()
    hidden = await hidden_for(db, tenant_id, user_id)
    return render([(a, name) for a, name in rows], tz, company, hidden)
