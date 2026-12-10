"""Activity reminders: at the time someone chose, the person it is assigned to gets a browser
notification. Each reminder goes once; moving the activity's due time re-arms it."""

from datetime import timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.crm.field_security import hidden_for, scrub_text, task_text
from janus_api.crm.models import Activity, Contact
from janus_api.push import service as push

IST = timezone(timedelta(hours=5, minutes=30))
KIND = {"call": "Call", "meeting": "Meeting", "email": "Email", "task": "Task"}


def message(activity: Activity, customer: str | None, hidden: frozenset[str]) -> dict[str, str]:
    """The notification as its person reads the activity in Janus: `hidden` is what their role
    hides (`task_text`, then `scrub_text`, as on their screens)."""
    when = ""
    if activity.due_at is not None:
        local = activity.due_at.astimezone(IST)
        when = "today" if activity.all_day else local.strftime("at %-I:%M %p")
        if local.date() != now().astimezone(IST).date():
            time = "" if activity.all_day else local.strftime(", %-I:%M %p")
            when = local.strftime("%-d %b") + time
    who = f" · {customer}" if customer else ""
    subject = task_text(activity, hidden)[0]
    return {
        "title": f"{KIND.get(activity.kind, 'To-do')} {when}".strip(),
        "body": scrub_text(f"{subject}{who}", hidden)[:200],
        "url": f"/activities?open={activity.id}",
        "tag": f"activity-{activity.id}",
    }


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Sends one due reminder; False when none is due."""
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_activity_reminder()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        activity = await db.get(Activity, claim.id)
        if activity is None:
            raise RuntimeError("Claimed reminder is missing")
        # Marked first: a push service that is down must not make the worker repeat it forever.
        activity.reminded_at = now()
        customer = None
        if activity.contact_id is not None:
            customer = await db.scalar(
                select(Contact.name).where(
                    Contact.tenant_id == activity.tenant_id, Contact.id == activity.contact_id
                )
            )
        await db.flush()
        hidden = await hidden_for(db, claim.tenant_id, claim.assigned_to)
        browsers = await push.send_to_user(
            db, claim.assigned_to, [claim.tenant_id], message(activity, customer, hidden)
        )
        await set_context(db, tenant_id=claim.tenant_id)
        record(
            db,
            "activity.reminded",
            tenant_id=claim.tenant_id,
            details={
                "activity_id": activity.id,
                "user_id": claim.assigned_to,
                "browsers": browsers,
            },
        )
        return True
