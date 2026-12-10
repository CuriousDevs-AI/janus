"""Workflow steps that reach people and other apps, and change deals: Notify a person, Send an
email, Call a webhook, Update the deal, and the figures a scheduled run's steps can use.

Each acts as the person the run acts as (`call.who`), with their current permissions and reach,
and says in a test run what it would do without doing it. Registered in engine.STEPS/HANDLERS.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.business.engine import (
    LOST_CATEGORIES,
    RetryLater,
    Runner,
    SavedText,
    StepCall,
    StepError,
    _day,
    _fill,
    _saved_text,
    _user_name,
    rupees,
)
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now

CRM = "workspace=crm-sales"
OPEN_LEAD = ("new", "contacted", "qualified")
CLOSED_DEAL = ("won", "lost")


async def company_zone(db: AsyncSession, tenant_id: int) -> ZoneInfo:
    from janus_api.org.models import Tenant

    name = await db.scalar(select(Tenant.timezone).where(Tenant.id == tenant_id))
    try:
        return ZoneInfo(str(name or "Asia/Kolkata"))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Kolkata")


def _optional(template: object, values: dict[str, dict[str, Any]], name: str) -> str:
    return _fill(template, values, name) if isinstance(template, str) and template.strip() else ""


def _optional_saved(template: object, call: StepCall, name: str, limit: int) -> SavedText | None:
    """A text a step saves inside Janus (`_saved_text`), when the step sets one."""
    if isinstance(template, str) and template.strip():
        return _saved_text(template, call.record, name, limit)
    return None


def _record_link(call: StepCall) -> tuple[str, int | None]:
    """Where a notification about the run's record opens."""
    deal_id = call.record.refs.get("deal_id")
    if isinstance(deal_id, int) and "deal" in call.record.values:
        return f"/deals/{deal_id}?{CRM}", deal_id
    lead_id = call.record.refs.get("lead_id")
    if isinstance(lead_id, int) and "lead" in call.record.values:
        return f"/leads/{lead_id}?{CRM}", lead_id
    return f"/automations/{call.run.workflow_id}?workspace=business&tab=runs", None


async def _person(db: AsyncSession, call: StepCall, to: str) -> tuple[int, str, str]:
    """The team member a step is for: (user id, name, a note when it fell back to someone)."""
    from janus_api.org import overview as org

    note = ""
    if to == "owner":
        raw = call.record.raw
        owner = str((raw.get("deal") or {}).get("owner") or (raw.get("lead") or {}).get("owner"))
        if owner.isdigit():
            user_id = int(owner)
        else:
            user_id, note = call.who.user_id, " (the record has no owner)"
    elif to == "runner":
        user_id = call.who.user_id
    elif to.isdigit():
        user_id = int(to)
    else:
        raise StepError("missing_config", "Choose who this step is for.")
    if await org.active_role(db, call.run.tenant_id, user_id) is None:
        raise StepError("invalid_person", "The person this step is for is no longer a member.")
    return user_id, await _user_name(db, user_id), note


# --- Notify a person -----------------------------------------------------------------------------


async def notify_person(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Tell a team member in the bell; the worker then sends it to their browsers (and email) as
    their notification settings say (kind "automation")."""
    from janus_api.crm import notifications

    to = str(call.config.get("to") or "")
    if to == "customer":
        raise StepError("invalid_config", "A notification goes to a team member.")
    user_id, name, note = await _person(db, call, to)
    title = _fill(call.config.get("title"), call.record.values, "title")[:200]
    body = _optional(call.config.get("message"), call.record.values, "message")[:300]
    link, record_id = _record_link(call)
    if call.test:
        return {"detail": f"Would tell {name}{note}: “{title}”", "output": {}}
    await notifications.tell(
        db,
        call.run.tenant_id,
        user_id,
        "automation",
        title,
        link,
        body=body,
        record_id=record_id,
    )
    return {
        "detail": f"Told {name}{note}: “{title}”",
        "output": {"userId": str(user_id), "title": title},
    }


# --- Send an email -------------------------------------------------------------------------------


async def _template(db: AsyncSession, tenant_id: int, raw: object) -> Any:
    from janus_api.crm.template_models import MessageTemplate

    if raw in (None, ""):
        return None
    try:
        template_id = int(str(raw))
    except ValueError:
        raise StepError("template_unavailable", "Choose the email template again.") from None
    template = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.id == template_id,
            MessageTemplate.channel == "email",
            MessageTemplate.archived_at.is_(None),
        )
    )
    if template is None:
        raise StepError("template_unavailable", "The step's email template is gone or archived.")
    return template


def _flat(values: dict[str, dict[str, Any]]) -> dict[str, str]:
    return {
        f"{group}.{key}": str(value)
        for group, fields in values.items()
        for key, value in fields.items()
        if value not in (None, "")
    }


def _texts(call: StepCall, template: Any) -> tuple[str, str]:
    """The email's subject and text, before its {{fields}} are filled."""
    from janus_api.crm.sequences_send import template_body

    subject, body = "", ""
    if template is not None:
        subject, body, _ = template_body(template)
    subject = str(call.config.get("subject") or "").strip() or subject
    body = str(call.config.get("body") or "").strip() or body
    if not subject or not body:
        raise StepError(
            "missing_config", "Choose an email template, or write the subject and text."
        )
    return subject, body


async def _not_contactable(db: AsyncSession, tenant_id: int, contact: Any) -> str | None:
    """Why the customer must not be emailed: they asked not to be contacted, unsubscribed,
    complained, or their address bounced."""
    from janus_api.channels.models import SuppressionEntry

    if contact.do_not_contact:
        return "the customer asked not to be contacted"
    if not contact.email:
        return "the customer has no email address"
    from janus_api.privacy.consent import withdrawn

    if await withdrawn(db, tenant_id, contact.id, "marketing_email"):
        return "the customer withdrew consent for marketing email"
    reason = await db.scalar(
        select(SuppressionEntry.reason).where(
            SuppressionEntry.tenant_id == tenant_id,
            or_(
                SuppressionEntry.contact_id == contact.id,
                SuppressionEntry.recipient == contact.email.lower(),
            ),
        )
    )
    if reason is not None:
        return {
            "unsubscribe": "the customer unsubscribed from emails",
            "complaint": "the customer marked an earlier email as spam",
            "bounce": "the customer's address bounced",
        }.get(str(reason), "the customer's address is on the do-not-email list")
    return None


async def _sandboxed(db: AsyncSession, tenant_id: int) -> bool:
    from janus_api.backup import sandbox

    return await sandbox.is_sandbox(db, tenant_id)


def _not_sent() -> dict[str, Any]:
    from janus_api.backup import sandbox

    return {"detail": sandbox.NOT_SENT, "output": {"sent": False, "reason": "sandbox"}}


async def send_email(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    to = str(call.config.get("to") or "")
    if to == "customer":
        return await _email_customer(db, call)
    return await _email_member(db, call, to)


async def _email_customer(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Email the run's customer. On the live system it goes from the company's connected mailbox
    (the chat outbox, as a sequence's email: unsubscribe link and header, threaded in their chat);
    anywhere else it is printed to the server log and never delivered."""
    from janus_api.channels.unsubscribe import unsubscribe_links
    from janus_api.core import email
    from janus_api.crm import sequences_send as send
    from janus_api.crm.models import Contact, Lead

    if "leads:write" not in call.who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot contact customers.")
    lead_id = call.record.refs.get("lead_id")
    if not isinstance(lead_id, int):
        raise StepError("missing_record", "This run is not about a lead or deal.")
    tenant_id = call.run.tenant_id
    row = (
        await db.execute(
            select(Lead, Contact)
            .join(Contact, (Contact.id == Lead.contact_id) & (Contact.tenant_id == Lead.tenant_id))
            .where(Lead.tenant_id == tenant_id, Lead.id == lead_id)
        )
    ).first()
    if row is None:
        raise StepError("record_missing", "The lead no longer exists.")
    lead, contact = row
    template = await _template(db, tenant_id, call.config.get("templateId"))
    subject_raw, body_raw = _texts(call, template)
    blocked = await _not_contactable(db, tenant_id, contact)
    if blocked:
        detail = f"Not sent: {blocked}"
        return {
            "detail": ("Would not send: " if call.test else "Not sent: ") + blocked,
            "output": {"sent": False, "reason": detail},
        }
    values = {
        **await send.context(db, tenant_id, lead, contact, lead.owner_id),
        **_flat(call.record.values),
    }
    missing: list[str] = []
    subject = send.fill(subject_raw, values, missing)[:500]
    live = get_settings().environment == "production"
    if call.test:
        how = "from your connected mailbox" if live else "(printed in the server log here)"
        return {"detail": f"Would email {contact.email} {how}: “{subject}”", "output": {}}
    if await _sandboxed(db, tenant_id):
        return _not_sent()
    if not live:
        _, page = unsubscribe_links(tenant_id, contact.id)
        body = send.UNSUBSCRIBE.sub(page, send.fill(body_raw, values, []))
        if page not in body:
            body = f"{body}\n\n—\nDon't want these emails? Unsubscribe: {page}"
        sender = (
            email.get_sender()
            if get_settings().email_backend == "console"
            else email.ConsoleEmailSender()
        )
        try:
            await sender.send(contact.email, subject, body)
        except ApiError as error:
            raise RetryLater("email_unavailable", error.message) from error
        return {
            "detail": f"Emailed {contact.email}: “{subject}” (not delivered: this is not the live "
            "system, so it was printed in the server log)",
            "output": {"sent": False, "to": contact.email, "subject": subject},
        }
    account = await send.channel_account(db, "email", None)
    if account is None or not await send.is_connected(db, account):
        raise StepError(
            "mailbox_not_connected",
            "Connect a mailbox in Customer chats before a workflow can email customers.",
        )
    from janus_api.crm.template_models import MessageTemplate

    # The written email, in the shape the outbox sends (not saved as a template).
    shaped = MessageTemplate(channel="email", subject=subject_raw, body_text=body_raw)
    thread = await send.thread_for(db, account, contact, lead)
    name = str(call.record.values.get("workflow", {}).get("name") or "a workflow")
    try:
        message_id = await send.send_email(
            db,
            account=account,
            thread=thread,
            contact=contact,
            template=shaped,
            config={},
            values=values,
            sender_id=call.who.user_id,
            client_key=call.key,
            marks={
                "workflow_id": call.run.workflow_id,
                "workflow_name": f"Workflow: {name}",
                "template_id": template.id if template is not None else None,
            },
            label=f"Workflow “{name}”",
            first=True,
        )
    except send.StepError as error:
        raise StepError(error.code, error.message) from error
    return {
        "detail": f"Sending to {contact.email} from {account.label or 'your mailbox'}: “{subject}”",
        "output": {"sent": True, "to": contact.email, "messageId": str(message_id)},
    }


async def _email_member(db: AsyncSession, call: StepCall, to: str) -> dict[str, Any]:
    """Email a team member at their sign-in address, from Janus (as its own emails go)."""
    from janus_api.auth.models import User
    from janus_api.core import email

    user_id, name, note = await _person(db, call, to)
    address = await db.scalar(select(User.email).where(User.id == user_id))
    if not address:
        raise StepError("no_email", f"{name} has no email address.")
    template = await _template(db, call.run.tenant_id, call.config.get("templateId"))
    subject_raw, body_raw = _texts(call, template)
    values = _flat(call.record.values)
    from janus_api.crm.sequences_send import fill

    subject = fill(subject_raw, values, [])[:200]
    if call.test:
        return {"detail": f"Would email {name}{note} at {address}: “{subject}”", "output": {}}
    if await _sandboxed(db, call.run.tenant_id):
        return _not_sent()
    workflow = str(call.record.values.get("workflow", {}).get("name") or "a workflow")
    body = (
        fill(body_raw, values, []) + f"\n\n—\nSent by the workflow “{workflow}” in Janus. "
        "Ask the person who manages it to change who gets it."
    )
    try:
        await email.get_sender().send(str(address), subject, body)
    except ApiError as error:
        raise RetryLater("email_unavailable", error.message) from error
    return {
        "detail": f"Emailed {name}{note}: “{subject}”",
        "output": {"userId": str(user_id), "subject": subject},
    }


# --- Call a webhook ------------------------------------------------------------------------------


def _payload(call: StepCall) -> dict[str, Any]:
    record = {
        group: dict(fields) for group, fields in call.record.values.items() if group != "workflow"
    }
    return {
        "event": str(call.run.event.get("trigger") or ""),
        "workflow": {
            "id": str(call.run.workflow_id),
            "name": str(call.record.values.get("workflow", {}).get("name") or ""),
        },
        "run": str(call.run.id),
        "sentAt": now().isoformat(),
        "record": record,
    }


async def call_webhook(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    from urllib.parse import urlsplit

    from janus_api.business import webhooks

    url = str(call.config.get("url") or "").strip()
    if not url:
        raise StepError("missing_config", "Enter the https address to send to.")
    host = urlsplit(url).hostname or url
    generation = call.config.get("secretGeneration", 1)
    generation = generation if isinstance(generation, int) and generation > 0 else 1
    try:
        if call.test:
            await webhooks.checked_address(url)
            return {
                "detail": f"Would send the record to {host}, signed (nothing is sent in a test)",
                "output": {},
            }
        if await _sandboxed(db, call.run.tenant_id):
            return _not_sent()
        status = await webhooks.post(
            url,
            _payload(call),
            webhooks.signing_secret(call.run.tenant_id, call.run.workflow_id, generation),
            call.key,
        )
    except webhooks.WebhookError as error:
        if error.retry:
            raise RetryLater(error.code, error.message) from error
        raise StepError(error.code, error.message) from error
    return {"detail": f"Sent to {host}: HTTP {status}", "output": {"status": status, "host": host}}


# --- Update the deal -----------------------------------------------------------------------------


def _actor(who: Runner, tenant_id: int) -> Any:
    """The deal service's view of the person a run acts as (no session; it is never saved)."""
    return SimpleNamespace(
        user=SimpleNamespace(id=who.user_id, name=who.name),
        session=SimpleNamespace(tenant_id=tenant_id, user_id=who.user_id),
        permissions=sorted(who.permissions),
    )


async def _close_date(db: AsyncSession, call: StepCall, current: date | None) -> date | None:
    raw_date = str(call.config.get("closeDate") or "").strip()
    if raw_date:
        try:
            return date.fromisoformat(raw_date)
        except ValueError:
            raise StepError("invalid_config", "The close date is not a date.") from None
    days = call.config.get("closeInDays")
    if days in (None, ""):
        return current
    try:
        count = int(str(days))
    except ValueError:
        raise StepError("invalid_config", "The close date must be 0 to 365 days ahead.") from None
    if not 0 <= count <= 365:
        raise StepError("invalid_config", "The close date must be 0 to 365 days ahead.")
    zone = await company_zone(db, call.run.tenant_id)
    return now().astimezone(zone).date() + timedelta(days=count)


async def update_deal(db: AsyncSession, call: StepCall) -> dict[str, Any]:
    """Change the run's deal through the deal service the deal screen uses (crm/deals.py): the
    same stage rules, history, audit, follow-ups closed on won or lost, and the workflows a stage
    change starts. A new owner must be in the team of the person the run acts as."""
    from janus_api.crm import deals, notifications, schemas
    from janus_api.crm import service as crm_service
    from janus_api.crm.models import Deal, Lead
    from janus_api.org import overview as org

    if "leads:write" not in call.who.permissions:
        raise StepError("forbidden", "The person this run acts for cannot update deals.")
    deal_id = call.record.refs.get("deal_id")
    if not isinstance(deal_id, int):
        raise StepError("missing_record", "This run is not about a deal.")
    tenant_id = call.run.tenant_id
    row = (
        await db.execute(
            select(Deal, Lead)
            .join(Lead, (Lead.id == Deal.lead_id) & (Lead.tenant_id == Deal.tenant_id))
            .where(Deal.tenant_id == tenant_id, Deal.id == deal_id)
            .with_for_update(of=Deal)
        )
    ).first()
    if row is None:
        raise StepError("record_missing", "The deal no longer exists.")
    deal, lead = row
    config = call.config
    stage = str(config.get("stage") or "").strip() or deal.stage
    amount = deal.amount
    if str(config.get("amount") or "").strip():
        try:
            amount = Decimal(str(config["amount"])).quantize(Decimal("0.01"))
        except InvalidOperation:
            raise StepError(
                "invalid_config", "The deal value must be an amount in rupees."
            ) from None
        if amount < 0:
            raise StepError("invalid_config", "The deal value cannot be negative.")
    close = await _close_date(db, call, deal.expected_close_at)
    # Saved on the deal as the record holds it; said in the run as the run person sees it.
    next_text = _optional_saved(config.get("nextStep"), call, "nextStep", 500)
    next_step = next_text.saved if next_text else ""
    lost_category = None
    lost_reason = ""
    # Only a step that sets the stage says why a deal is lost; one that leaves it keeps the reason.
    if stage == "lost" and str(config.get("stage") or "").strip():
        category = str(config.get("lostCategory") or "other")
        lost_category = category if category in LOST_CATEGORIES else "other"
        reason = _optional_saved(config.get("lostReason"), call, "lostReason", 1000)
        lost_reason = reason.saved if reason and reason.saved else "Closed by a workflow"
    elif stage == deal.stage:
        lost_category, lost_reason = deal.lost_category, deal.lost_reason
    owner_raw = str(config.get("ownerId") or "").strip()
    changes: list[str] = []
    if stage != deal.stage:
        changes.append(f"stage {deal.stage.replace('_', ' ')} → {stage.replace('_', ' ')}")
    if close != deal.expected_close_at:
        changes.append(f"close date {_day(close) or 'none'}")
    if format(amount, ".2f") != format(deal.amount, ".2f"):
        changes.append(f"value {rupees(amount)}")
    if next_text and next_step and next_step != (deal.next_step or ""):
        changes.append(f"next step “{next_text.shown}”")
    new_owner: int | None = None
    if owner_raw:
        if "leads:assign" not in call.who.permissions:
            raise StepError("forbidden", "The person this run acts for cannot assign deals.")
        if not owner_raw.isdigit() or await org.active_role(db, tenant_id, int(owner_raw)) is None:
            raise StepError("invalid_owner", "The chosen owner is not an active member.")
        reach = await crm_service.visible_owners(
            db, tenant_id, call.who.user_id, sorted(call.who.permissions)
        )
        new_owner = int(owner_raw)
        owner_name = await _user_name(db, new_owner)
        if reach is not None and new_owner not in reach:
            runs_as = call.who.name or "the person this runs as"
            raise StepError("outside_team", f"{owner_name} is not in the team of {runs_as}.")
        if new_owner != (deal.owner_id or lead.owner_id):
            changes.append(f"owner {owner_name}")
        else:
            new_owner = None
    if not changes:
        return {"detail": "The deal already has these values", "output": {"dealId": deal_id}}
    try:
        data = schemas.DealUpdate(
            name=deal.name,
            amount=amount,
            stage=cast(Any, stage),
            expectedCloseAt=close,
            lostCategory=cast(Any, lost_category),
            lostReason=lost_reason,
            version=deal.version,
            **({"nextStep": next_step} if next_step else {}),
        )
    except ValueError as error:
        raise StepError("invalid_config", str(error).splitlines()[-1][:300]) from None
    words = "; ".join(changes)
    savepoint = await db.begin_nested() if call.test else None
    try:
        await deals.apply_update(db, tenant_id, call.who.user_id, deal, lead, data)
        if new_owner is not None:
            old_owner = deal.owner_id or lead.owner_id
            await notifications.leads_assigned(db, tenant_id, call.who.user_id, new_owner, [lead])
            previous = {lead.id: lead.owner_id}
            lead.owner_id = new_owner
            await crm_service._hand_over(db, tenant_id, previous, new_owner)
            await db.refresh(deal)
            await deals.owner_changed(db, deal, call.who.user_id, old_owner, new_owner)
        await db.flush()
    except ApiError as error:
        raise StepError(error.code, error.message) from error
    finally:
        if savepoint is not None:
            await savepoint.rollback()
    if call.test:
        return {"detail": f"Would change the deal: {words}", "output": {}}
    return {"detail": f"Changed the deal: {words}", "output": {"dealId": deal_id}}


# --- A scheduled run's figures -------------------------------------------------------------------


async def summary_values(
    db: AsyncSession, tenant_id: int, who: Runner
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Counts over what `who` can see, for {{summary.open_deals}} and If/else rules: shown values
    (₹ grouped), and raw values (numbers) for comparing."""
    from janus_api.crm.crm_access import crm_scope
    from janus_api.crm.models import Activity, Deal, Lead

    scope = await crm_scope(db, tenant_id, who.user_id, sorted(who.permissions))
    zone = await company_zone(db, tenant_id)
    moment = now().astimezone(zone)
    today = moment.date()
    day_start = datetime.combine(today, time(0), zone)
    week_start = today - timedelta(days=today.weekday())
    month_start = datetime.combine(today.replace(day=1), time(0), zone)
    open_lead = (*scope.leads(), Lead.stage.in_(OPEN_LEAD))
    open_deal = (*scope.deals(), Deal.stage.not_in(CLOSED_DEAL))

    async def count(*where: Any, model: Any = Lead) -> int:
        return int(await db.scalar(select(func.count()).select_from(model).where(*where)) or 0)

    async def total(*where: Any) -> Decimal:
        return Decimal(
            await db.scalar(select(func.coalesce(func.sum(Deal.amount), 0)).where(*where))
        )

    closing = (
        *open_deal,
        Deal.expected_close_at >= week_start,
        Deal.expected_close_at <= week_start + timedelta(days=6),
    )
    won = (*scope.deals(), Deal.stage == "won", Deal.won_at >= month_start)
    raw: dict[str, Any] = {
        "new_leads_yesterday": await count(
            *scope.leads(),
            Lead.created_at >= day_start - timedelta(days=1),
            Lead.created_at < day_start,
        ),
        "open_leads": await count(*open_lead),
        "follow_ups_due": await count(*open_lead, Lead.next_follow_up_on <= today),
        "overdue_tasks": await count(
            *scope.activities(),
            Activity.completed_at.is_(None),
            Activity.due_at < moment,
            model=Activity,
        ),
        "open_deals": await count(*open_deal, model=Deal),
        "pipeline_value": await total(*open_deal),
        "closing_this_week": await count(*closing, model=Deal),
        "closing_this_week_value": await total(*closing),
        "won_this_month": await count(*won, model=Deal),
        "won_this_month_value": await total(*won),
        "date": today.isoformat(),
    }
    shown = {
        key: rupees(value) if isinstance(value, Decimal) else value for key, value in raw.items()
    }
    shown["date"] = today.strftime("%-d %b %Y")
    return shown, raw
