"""The 9:30 morning summary: what each person has overdue and due today, by email and push.

Once per person, company and India day, only when there is something to do, and only for people
who have not turned it off (Activities → Morning summary).
"""

from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.core import email
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm.models import Activity, ActivityDigest, Contact
from janus_api.push import service as push

IST = timezone(timedelta(hours=5, minutes=30))
SHOWN = 8


def _today() -> date:
    return now().astimezone(IST).date()


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=IST)


def compose(
    name: str, overdue: int, today: int, items: list[tuple[str, str, datetime | None, bool]]
) -> tuple[str, str]:
    """Subject and plain-text body; items are (subject, customer, due, all-day), urgent first."""
    parts = [f"{today} due today"] + ([f"{overdue} overdue"] if overdue else [])
    subject = f"Your day: {', '.join(parts)}"
    lines = [f"Good morning {name.split(' ')[0] if name else ''},".replace(" ,", ","), ""]
    lines.append(f"You have {', '.join(parts)}.")
    lines.append("")
    for title, customer, due, all_day in items:
        when = ""
        if due is not None:
            local = due.astimezone(IST)
            if local.date() < _today():
                when = f"overdue since {local.strftime('%-d %b')}"
            elif not all_day:
                when = local.strftime("%-I:%M %p")
            else:
                when = "today"
        lines.append(
            f"- {title}{f' ({customer})' if customer else ''}{f' · {when}' if when else ''}"
        )
    more = overdue + today - len(items)
    if more > 0:
        lines.append(f"- and {more} more")
    lines += ["", "Open Activities in Janus to start."]
    return subject, "\n".join(lines)


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Sends one person's summary; False when nobody is due."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_morning_summary()"))).first()
        if claim is None:
            return False
        await send(db, claim)
        return True


async def send(db: AsyncSession, claim: Any) -> None:
    """One person's summary in one company (claim: tenant_id, user_id, email, name)."""
    await set_context(db, tenant_id=claim.tenant_id)
    today = _today()
    # Marked first, so a mail outage cannot send it twice; it is a nudge, not a record.
    await db.execute(
        insert(ActivityDigest)
        .values(tenant_id=claim.tenant_id, user_id=claim.user_id, last_sent_on=today)
        .on_conflict_do_update(
            constraint="uq_crm_activity_digests_person",
            set_={"last_sent_on": today, "updated_at": now()},
        )
    )
    tomorrow = _day_start(today + timedelta(days=1))
    open_mine = (
        Activity.tenant_id == claim.tenant_id,
        Activity.assigned_to == claim.user_id,
        Activity.completed_at.is_(None),
        Activity.deleted_at.is_(None),
    )
    overdue = int(
        await db.scalar(
            select(func.count(Activity.id)).where(*open_mine, Activity.due_at < _day_start(today))
        )
        or 0
    )
    due_today = int(
        await db.scalar(
            select(func.count(Activity.id)).where(
                *open_mine,
                Activity.due_at >= _day_start(today),
                Activity.due_at < tomorrow,
            )
        )
        or 0
    )
    rows = (
        await db.execute(
            select(Activity.subject, Contact.name, Activity.due_at, Activity.all_day)
            .outerjoin(
                Contact,
                (Contact.id == Activity.contact_id) & (Contact.tenant_id == Activity.tenant_id),
            )
            .where(*open_mine, Activity.due_at < tomorrow)
            .order_by((Activity.priority == "high").desc(), Activity.due_at)
            .limit(SHOWN)
        )
    ).all()
    # A task's subject is free text ("Call 98765 43210 about the ₹4 L order"): what this
    # person's role hides is taken out of it, as on their screen (crm/field_security).
    from janus_api.crm import field_security

    hidden = await field_security.hidden_for(db, claim.tenant_id, claim.user_id)
    items = [
        (field_security.scrub_text(str(s), hidden), str(c or ""), d, bool(a))
        for s, c, d, a in rows
    ]
    subject, body = compose(claim.name, overdue, due_today, items)
    try:
        await email.get_sender().send(claim.email, subject, body)
    except ApiError:
        pass
    browsers = await push.send_to_user(
        db,
        claim.user_id,
        [claim.tenant_id],
        {
            "title": subject,
            "body": items[0][0] if items else "",
            "url": "/activities",
            "tag": "morning-summary",
        },
    )
    await set_context(db, tenant_id=claim.tenant_id)
    record(
        db,
        "activity.morning_summary_sent",
        tenant_id=claim.tenant_id,
        details={
            "user_id": claim.user_id,
            "overdue": overdue,
            "today": due_today,
            "browsers": browsers,
        },
    )
