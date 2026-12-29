"""Outbound webhooks: CRM events sent as signed POSTs to addresses a company chooses.

- `emit` is called where the event happens (business.engine.enqueue_event for the events
  workflows already know; lead updates, new customers and completed tasks where they are saved).
  It adds one delivery per switched-on endpoint that chose the event, with a snapshot of the
  record as it was then, in the caller's transaction, so a write that rolls back sends nothing.
  A problem here is logged and never breaks the write that caused it.
- The worker's "webhooks" lane sends them (`deliver_once`). Each POST is signed exactly like a
  workflow's webhook step (business/webhooks.py): `X-Janus-Signature: sha256=<hex>` is an
  HMAC-SHA256 of "<X-Janus-Timestamp>.<body>" with the endpoint's signing secret, and
  `X-Janus-Delivery` is the event id, the same on every try. Only https addresses on the public
  internet are called (looked up first, the checked address used).
- A busy or unreachable receiver (timeout, 429, 5xx) is tried again after 1 minute, 5 minutes,
  30 minutes, 2 hours and 6 hours, then the delivery is marked failed. Any other answer is final.
  After DISABLE_AFTER failed tries in a row an endpoint is switched off, the person who added it
  is told, and its page says why.
"""

import json
import logging
from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.business import webhooks
from janus_api.core.security import cipher, now
from janus_api.core.tenancy import set_context
from janus_api.crm.field_security import (
    CLOSED,
    FieldPolicy,
    active_policy,
    hidden_for,
    redact_all,
    task_text,
)
from janus_api.crm.models import Activity, Contact, Deal, Lead
from janus_api.crm.quote_models import CrmQuote
from janus_api.developers.models import WebhookDelivery, WebhookEndpoint

log = logging.getLogger("janus")

EVENTS: dict[str, str] = {
    "lead.created": "A lead is added",
    "lead.updated": "A lead's details are changed",
    "lead.stage_changed": "A lead moves to another stage",
    "deal.stage_changed": "A deal moves to another stage",
    "deal.won": "A deal is won",
    "deal.lost": "A deal is lost",
    "customer.created": "A new customer is added",
    "quote.accepted": "A customer accepts a quote",
    "task.completed": "A task or activity is marked done",
}
# Automation triggers (business.engine.enqueue_event) that are also webhook events.
FROM_TRIGGER = {
    "lead_created": "lead.created",
    "lead_stage_changed": "lead.stage_changed",
    "deal_stage_changed": "deal.stage_changed",
    "deal_won": "deal.won",
    "deal_lost": "deal.lost",
    "quote_accepted": "quote.accepted",
}
BACKOFF = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
)
MAX_ATTEMPTS = len(BACKOFF) + 1
DISABLE_AFTER = 20
BATCH = 20


def _id(value: int | None) -> str | None:
    return str(value) if value is not None else None


def _when(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def customer_data(c: Contact) -> dict[str, Any]:
    return {
        "id": str(c.id),
        "name": c.name,
        "phone": c.phone_e164,
        "email": c.email,
        "company": c.company,
        "gstin": c.gstin,
        "createdAt": _when(c.created_at),
    }


def lead_data(lead: Lead) -> dict[str, Any]:
    return {
        "id": str(lead.id),
        "customerId": str(lead.contact_id),
        "crmId": _id(lead.crm_id),
        "stage": lead.stage,
        "source": lead.source,
        "sourceLabel": lead.source_label,
        "ownerId": _id(lead.owner_id),
        "requirement": lead.requirement,
        "campaign": lead.campaign,
        "nextFollowUpOn": _when(lead.next_follow_up_on),
        "createdAt": _when(lead.created_at),
    }


def deal_data(deal: Deal) -> dict[str, Any]:
    return {
        "id": str(deal.id),
        "leadId": str(deal.lead_id),
        "crmId": _id(deal.crm_id),
        "name": deal.name,
        "amount": str(deal.amount),
        "currency": "INR",
        "stage": deal.stage,
        "ownerId": _id(deal.owner_id),
        "expectedCloseOn": _when(deal.expected_close_at),
        "wonAt": _when(deal.won_at),
        "lostAt": _when(deal.lost_at),
        "lostReason": deal.lost_reason or None,
    }


async def snapshot(db: AsyncSession, tenant_id: int, ref: dict[str, int]) -> dict[str, Any]:
    """The records an event is about, as they are now (inside the event's own transaction)."""
    data: dict[str, Any] = {}
    if quote_id := ref.get("quote_id"):
        quote = await db.scalar(
            select(CrmQuote).where(CrmQuote.tenant_id == tenant_id, CrmQuote.id == quote_id)
        )
        if quote is not None:
            data["quote"] = {
                "id": str(quote.id),
                "number": quote.number,
                "version": quote.version,
                "status": quote.status,
                "dealId": str(quote.deal_id),
                "total": str(quote.total),
                "currency": "INR",
            }
            ref = {**ref, "deal_id": ref.get("deal_id") or quote.deal_id}
    if activity_id := ref.get("activity_id"):
        task = await db.scalar(
            select(Activity).where(Activity.tenant_id == tenant_id, Activity.id == activity_id)
        )
        if task is not None:
            data["task"] = {
                "id": str(task.id),
                "kind": task.kind,
                "subject": task.subject,
                "leadId": _id(task.lead_id),
                "dealId": _id(task.deal_id),
                "customerId": _id(task.contact_id),
                "assignedTo": _id(task.assigned_to),
                "dueAt": _when(task.due_at),
                "completedAt": _when(task.completed_at),
                "outcome": task.outcome,
            }
    if deal_id := ref.get("deal_id"):
        deal = await db.scalar(select(Deal).where(Deal.tenant_id == tenant_id, Deal.id == deal_id))
        if deal is not None:
            data["deal"] = deal_data(deal)
            ref = {**ref, "lead_id": ref.get("lead_id") or deal.lead_id}
    contact_id = ref.get("contact_id")
    if lead_id := ref.get("lead_id"):
        lead = await db.scalar(select(Lead).where(Lead.tenant_id == tenant_id, Lead.id == lead_id))
        if lead is not None:
            data["lead"] = lead_data(lead)
            contact_id = contact_id or lead.contact_id
    if contact_id:
        contact = await db.scalar(
            select(Contact).where(Contact.tenant_id == tenant_id, Contact.id == contact_id)
        )
        if contact is not None:
            data["customer"] = customer_data(contact)
    return data


async def as_seen(db: AsyncSession, tenant_id: int, data: Any, hidden: frozenset[str]) -> Any:
    """`data` as someone with `hidden` reads it in the app: a task's subject as on their screens
    (`task_text`), and no hidden field."""
    task = data.get("task") if isinstance(data, dict) else None
    if "owner" in hidden and isinstance(task, dict) and task.get("id"):
        made = await db.scalar(
            select(Activity).where(Activity.tenant_id == tenant_id, Activity.id == int(task["id"]))
        )
        if made is not None:
            data = {**data, "task": {**task, "subject": task_text(made, hidden)[0]}}
    return redact_all(data, hidden)


def envelope(event: str, data: dict[str, Any], *, test: bool = False) -> dict[str, Any]:
    return {
        "id": "evt_" + uuid4().hex,
        "type": event,
        "createdAt": now().isoformat(),
        "test": test,
        "data": data,
    }


async def emit(
    db: AsyncSession,
    tenant_id: int,
    event: str,
    ref: dict[str, int],
    *,
    change: dict[str, str] | None = None,
) -> None:
    """Queues `event` for every switched-on endpoint of the company that chose it."""
    if event not in EVENTS:
        return
    # The caller's own pending writes are flushed here, outside the guarded part below, so a
    # problem with them is theirs to see and never swallowed as a webhook problem.
    await db.flush()
    try:
        async with db.begin_nested():
            endpoints = (
                await db.execute(
                    select(WebhookEndpoint.id, WebhookEndpoint.created_by).where(
                        WebhookEndpoint.tenant_id == tenant_id,
                        WebhookEndpoint.status == "active",
                        WebhookEndpoint.events.contains([event]),
                    )
                )
            ).all()
            if not endpoints:
                return
            data = await snapshot(db, tenant_id, ref)
            if change:
                data["change"] = {"from": change.get("from"), "to": change.get("to")}
            payload = envelope(event, data)
            # Each endpoint gets only what the person who added it may see; with no maker
            # recorded, no hideable field.
            hidden: dict[int, frozenset[str]] = {}
            for endpoint_id, maker in endpoints:
                if maker is not None and maker not in hidden:
                    hidden[maker] = await hidden_for(db, tenant_id, maker)
                hides = CLOSED.hidden if maker is None else hidden[maker]
                db.add(
                    WebhookDelivery(
                        tenant_id=tenant_id,
                        endpoint_id=endpoint_id,
                        event=event,
                        event_id=payload["id"],
                        payload={**payload, "data": await as_seen(db, tenant_id, data, hides)},
                    )
                )
            await db.flush()
    except Exception as error:  # noqa: BLE001 - a webhook must never break the write itself
        log.warning(
            json.dumps(
                {
                    "event": "webhook_emit_failed",
                    "webhook_event": event,
                    "tenant_id": tenant_id,
                    "exception_type": type(error).__name__,
                }
            )
        )


async def emit_trigger(
    db: AsyncSession,
    tenant_id: int,
    trigger: str,
    ref: dict[str, int],
    change: dict[str, str] | None = None,
) -> None:
    """An automation trigger that is also a webhook event (enqueue_event calls this)."""
    if trigger in FROM_TRIGGER:
        await emit(db, tenant_id, FROM_TRIGGER[trigger], ref, change=change)


# --- Sending -------------------------------------------------------------------------------------


def secret_of(endpoint: WebhookEndpoint) -> str:
    return cipher().decrypt(endpoint.secret_encrypted.encode()).decode()


async def send(endpoint: WebhookEndpoint, delivery: WebhookDelivery) -> tuple[bool, bool]:
    """One try. Updates the delivery's code and error; returns (delivered, worth retrying)."""
    delivery.attempts += 1
    delivery.last_attempt_at = now()
    try:
        if endpoint.kind == "webhook":
            status = await webhooks.post(
                endpoint.url,
                delivery.payload,
                secret_of(endpoint),
                delivery.event_id,
                headers={"X-Janus-Event": delivery.event},
            )
        else:
            from janus_api.plugins.alerts import message

            data = delivery.payload.get("data") or {}
            status = await webhooks.post(
                secret_of(endpoint),
                message(endpoint.kind, delivery.event, data),
                None,
                delivery.event_id,
            )
    except webhooks.WebhookError as error:
        delivery.response_code = error.status
        delivery.last_error = error.message[:300]
        return False, error.retry
    delivery.response_code = status
    delivery.last_error = None
    delivery.status = "delivered"
    delivery.delivered_at = now()
    return True, False


async def _switch_off(db: AsyncSession, endpoint: WebhookEndpoint) -> None:
    from janus_api.crm.notifications import tell

    endpoint.status = "disabled"
    endpoint.disabled_at = now()
    endpoint.disabled_reason = (
        f"Switched off after {DISABLE_AFTER} failed tries in a row. "
        "Fix the receiving address, then switch it back on."
    )
    await db.execute(
        update(WebhookDelivery)
        .where(
            WebhookDelivery.tenant_id == endpoint.tenant_id,
            WebhookDelivery.endpoint_id == endpoint.id,
            WebhookDelivery.status == "pending",
        )
        .values(status="failed", last_error="Not sent: the endpoint was switched off.")
    )
    record(
        db,
        "webhook.disabled",
        tenant_id=endpoint.tenant_id,
        details={"endpoint_id": endpoint.id, "url": endpoint.url[:200]},
    )
    alert = endpoint.kind != "webhook"
    name = endpoint.description if alert else endpoint.url
    await tell(
        db,
        endpoint.tenant_id,
        endpoint.created_by,
        "automation",
        "Alerts to a channel were switched off" if alert else "A webhook was switched off",
        "/plugins?workspace=business" if alert else "/business/developers?workspace=business",
        body=f"{name[:120]} failed {DISABLE_AFTER} times in a row.",
    )


Makers = dict[tuple[int, int], FieldPolicy | None]


async def _maker_access(
    db: AsyncSession, endpoint: WebhookEndpoint, makers: Makers
) -> FieldPolicy | None:
    """What the endpoint's maker may see now (CLOSED with no maker recorded), or None when they
    are no longer an active member. Read once per maker per batch."""
    maker = endpoint.created_by
    if maker is None:
        return CLOSED
    key = (endpoint.tenant_id, maker)
    if key not in makers:
        makers[key] = await active_policy(db, endpoint.tenant_id, maker)
    return makers[key]


async def deliver(db: AsyncSession, delivery_id: int, makers: Makers) -> None:
    """Tries one due delivery (the worker's claim already pushed it back a few minutes), with
    no more than the endpoint's maker may see at this try: their access may have changed since
    it was queued, and nothing is sent for someone who is no longer a member."""
    row = (
        await db.execute(
            select(WebhookDelivery, WebhookEndpoint)
            .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
            .where(WebhookDelivery.id == delivery_id, WebhookDelivery.status == "pending")
            .with_for_update(of=WebhookDelivery)
        )
    ).first()
    if row is None:
        return
    delivery, endpoint = row
    if endpoint.status != "active":
        delivery.status = "failed"
        delivery.last_error = "Not sent: the endpoint was switched off."
        return
    access = await _maker_access(db, endpoint, makers)
    if access is None:
        delivery.status = "failed"
        delivery.last_error = (
            "Not sent: the person who added this endpoint is no longer an active member."
        )
        return
    if access.hidden:
        payload = dict(delivery.payload)
        data = await as_seen(db, endpoint.tenant_id, payload.get("data"), access.hidden)
        delivery.payload = {**payload, "data": data}
    delivered, retry = await send(endpoint, delivery)
    if delivered:
        endpoint.failure_streak = 0
        return
    if retry and delivery.attempts < MAX_ATTEMPTS:
        delivery.next_attempt_at = now() + BACKOFF[delivery.attempts - 1]
    else:
        delivery.status = "failed"
    endpoint.failure_streak += 1
    if endpoint.failure_streak >= DISABLE_AFTER:
        await _switch_off(db, endpoint)


async def deliver_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Sends up to BATCH due deliveries of one company; False when none is due."""
    async with factory() as db, db.begin():
        claimed = (
            await db.execute(
                text("SELECT * FROM public.claim_webhook_deliveries(:n)"), {"n": BATCH}
            )
        ).all()
    if not claimed:
        return False
    makers: Makers = {}
    for item in claimed:
        try:
            async with factory() as db, db.begin():
                await set_context(db, tenant_id=int(item.tenant_id))
                await deliver(db, int(item.id), makers)
        except Exception as error:  # noqa: BLE001 - one bad delivery must not stop the rest
            log.warning(
                json.dumps(
                    {
                        "event": "webhook_delivery_crashed",
                        "delivery_id": int(item.id),
                        "exception_type": type(error).__name__,
                    }
                )
            )
    return True
