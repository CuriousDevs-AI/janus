"""Slack and Microsoft Teams: a message in a channel when a lead, deal, quote or task moves.

One address per channel, pasted once. An alert is a delivery like the signed webhooks of Business →
Developers (developers/outbound.py): the same events, queue, retries and switch-off, and only
what the person who connected it may see. Only the message differs (`message`).

  Slack  an app's Incoming Webhook, https://hooks.slack.com/services/…
         https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks
  Teams  the Workflows app's "Post to a channel when a webhook request is received"; the older
         Office 365 connectors stopped working in May 2026.
         https://learn.microsoft.com/en-us/microsoftteams/platform/webhooks-and-connectors/how-to/add-incoming-webhook

The address lets anyone post to the channel, so it is kept encrypted and never shown again. The
words come from customers too (a web form's name field), so they are sent as plain text: no link,
mention or formatting in them works.
"""

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.business import webhooks
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.developers.models import WebhookDelivery, WebhookEndpoint
from janus_api.org.service import lock_workspace
from janus_api.plugins import schemas
from janus_api.plugins.models import PluginConnection

if TYPE_CHECKING:
    from janus_api.plugins.schemas import TestCheck

# plugin → webhook_endpoints.kind
KINDS = {"slack": "slack", "microsoft_teams": "teams"}
NAMES = {"slack": "Slack", "teams": "Microsoft Teams"}
SLACK_HOSTS = {"hooks.slack.com", "hooks.slack-gov.com"}
OLD_TEAMS = (".webhook.office.com", "outlook.office.com", "outlook.office365.com")
MAX_ACCOUNTS = 20


def check_address(kind: str, url: str) -> str:
    """The address, when it can be this app's; refuses a mistaken paste in words."""
    url = url.strip()
    problem = webhooks.url_problem(url)
    if problem:
        raise ApiError("invalid_address", "Janus cannot call this address: " + problem, 422)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if kind == "slack" and (host not in SLACK_HOSTS or not parts.path.startswith("/services/")):
        raise ApiError(
            "invalid_address",
            "Paste the Incoming Webhook address from your Slack app. It starts with "
            "https://hooks.slack.com/services/.",
            422,
        )
    if kind == "teams" and host.endswith(OLD_TEAMS):
        raise ApiError(
            "invalid_address",
            "This is an old Office 365 connector, which Microsoft switched off in May 2026. In "
            "Teams, make a workflow “Post to a channel when a webhook request is received” and "
            "paste its address.",
            422,
        )
    if kind == "teams" and host in SLACK_HOSTS:
        raise ApiError("invalid_address", "This is a Slack address: connect Slack instead.", 422)
    return url


def _shown(url: str) -> str:
    return f"https://{urlsplit(url).hostname}/…"


# ── The message ───────────────────────────────────────────────────────────────────────────────


def _rupees(amount: object) -> str:
    try:
        return f"₹{float(str(amount)):,.0f}"
    except ValueError:
        return ""


def lines(event: str, data: dict[str, Any]) -> tuple[str, list[str], str]:
    """(headline, lines, the record's page in Janus) for one event. Phone numbers and email
    addresses are left out: a channel is read by more people than the customer's record is."""
    lead, deal = data.get("lead") or {}, data.get("deal") or {}
    quote, task = data.get("quote") or {}, data.get("task") or {}
    customer = data.get("customer") or {}
    who = " · ".join(str(customer[k]) for k in ("name", "company") if customer.get(k))
    change = data.get("change") or {}
    moved = str(change.get("to") or deal.get("stage") or lead.get("stage") or "").replace("_", " ")
    title = {
        "lead.created": "New lead",
        "lead.updated": "Lead updated",
        "lead.stage_changed": f"Lead moved to {moved}" if moved else "Lead moved",
        "deal.stage_changed": f"Deal moved to {moved}" if moved else "Deal moved",
        "deal.won": "Deal won",
        "deal.lost": "Deal lost",
        "customer.created": "New customer",
        "quote.accepted": "Quote accepted",
        "task.completed": "Task done",
        "ping": "Janus is connected. Alerts will appear in this channel.",
    }.get(event, "Update from Janus")
    out = []
    if who:
        out.append(who)
    if quote:
        out.append(
            " · ".join(
                p for p in (str(quote.get("number") or ""), _rupees(quote.get("total"))) if p
            )
        )
    elif deal:
        value = _rupees(deal["amount"]) if deal.get("amount") is not None else ""
        out.append(" · ".join(p for p in (str(deal.get("name") or ""), value) if p))
        if event == "deal.lost" and deal.get("lostReason"):
            out.append(f"Reason: {deal['lostReason']}")
    elif event == "lead.created":
        if lead.get("requirement"):
            out.append(str(lead["requirement"]))
        source = str(lead.get("sourceLabel") or lead.get("source") or "").replace("_", " ")
        if source:
            out.append(f"From: {source}")
    if task.get("subject"):
        out.append(str(task["subject"]))
    page = (
        f"/deals/{deal['id']}"
        if deal.get("id")
        else f"/leads/{lead['id']}"
        if lead.get("id")
        else f"/customers/{customer['id']}"
        if customer.get("id")
        else ""
    )
    link = f"{get_settings().frontend_url.rstrip('/')}{page}?workspace=crm-sales" if page else ""
    return title, [line[:500] for line in out if line], link


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def message(kind: str, event: str, data: dict[str, Any]) -> dict[str, Any]:
    title, body, link = lines(event, data)
    if kind == "slack":
        text = "\n".join([title, *body])[:2900]
        blocks: list[dict[str, Any]] = [
            {"type": "section", "text": {"type": "plain_text", "text": text}}
        ]
        if link:
            blocks.append(
                {
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": f"<{link}|Open in Janus>"}],
                }
            )
        return {"text": _escape(text), "blocks": blocks}

    def run(words: str, **style: str) -> dict[str, Any]:
        # A TextBlock reads Markdown; a RichTextBlock's runs are shown exactly as they are.
        return {
            "type": "RichTextBlock",
            "inlines": [{"type": "TextRun", "text": words, **style}],
        }

    card: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.2",
        "body": [run(title, weight="Bolder"), *(run(line) for line in body)],
    }
    if link:
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open in Janus", "url": link}]
    return {
        "type": "message",
        "attachments": [
            {
                "contentType": "application/vnd.microsoft.card.adaptive",
                "contentUrl": None,
                "content": card,
            }
        ],
    }


# ── Accounts ──────────────────────────────────────────────────────────────────────────────────


async def endpoint_of(
    db: AsyncSession, plugin: PluginConnection, *, lock: bool = False
) -> WebhookEndpoint:
    query = select(WebhookEndpoint).where(
        WebhookEndpoint.tenant_id == plugin.tenant_id,
        WebhookEndpoint.id == int((plugin.config or {}).get("endpoint_id") or 0),
        WebhookEndpoint.kind != "webhook",
    )
    endpoint: WebhookEndpoint | None = await db.scalar(query.with_for_update() if lock else query)
    if endpoint is None:
        raise ApiError("not_found", "This account sends no alerts.", 404)
    return endpoint


async def latest(
    db: AsyncSession, tenant_id: int, plugins: list[PluginConnection]
) -> dict[int, tuple[WebhookEndpoint, WebhookDelivery | None]]:
    """Per alert account, where it posts and its last alert, for its health."""
    ids = {
        int(p.config["endpoint_id"]): p.id
        for p in plugins
        if p.plugin in KINDS and (p.config or {}).get("endpoint_id")
    }
    if not ids:
        return {}
    endpoints = (
        await db.scalars(
            select(WebhookEndpoint).where(
                WebhookEndpoint.tenant_id == tenant_id, WebhookEndpoint.id.in_(ids)
            )
        )
    ).all()
    last = {
        d.endpoint_id: d
        for d in (
            await db.scalars(
                select(WebhookDelivery)
                .distinct(WebhookDelivery.endpoint_id)
                .where(WebhookDelivery.tenant_id == tenant_id, WebhookDelivery.endpoint_id.in_(ids))
                .order_by(WebhookDelivery.endpoint_id, WebhookDelivery.id.desc())
            )
        ).all()
    }
    return {ids[e.id]: (e, last.get(e.id)) for e in endpoints}


def _ordered(events: list[str]) -> list[str]:
    from janus_api.developers.outbound import EVENTS

    return [e for e in EVENTS if e in events]


async def connect(
    db: AsyncSession, actor: Actor, data: schemas.AlertConnectInput, ip: str
) -> schemas.ConnectionOut:
    from janus_api.plugins.service import connection_out

    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    kind = KINDS[data.plugin]
    url = check_address(kind, data.url.get_secret_value())
    count = len(
        (
            await db.scalars(
                select(WebhookEndpoint.id).where(
                    WebhookEndpoint.tenant_id == tenant_id, WebhookEndpoint.kind != "webhook"
                )
            )
        ).all()
    )
    if count >= MAX_ACCOUNTS:
        raise ApiError("too_many_alerts", f"A company may alert {MAX_ACCOUNTS} channels.", 422)
    endpoint = WebhookEndpoint(
        tenant_id=tenant_id,
        kind=kind,
        url=_shown(url),
        description=data.label,
        events=_ordered(list(data.events)),
        secret_encrypted=cipher().encrypt(url.encode()).decode(),
        created_by=user_id,
    )
    db.add(endpoint)
    await db.flush()
    plugin = PluginConnection(
        tenant_id=tenant_id,
        plugin=data.plugin,
        label=data.label,
        status="connected",
        config={"endpoint_id": endpoint.id},
        created_by=user_id,
    )
    db.add(plugin)
    await db.flush()
    # A wrong address is found now, not at the first lead: nothing is saved unless it answers.
    problem = await say_hello(endpoint)
    if problem:
        raise ApiError("alert_refused", problem, 422)
    record(
        db,
        "plugin.connected",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": plugin.plugin},
    )
    return await connection_out(db, actor, plugin.id)


async def say_hello(endpoint: WebhookEndpoint) -> str | None:
    """Posts a hello in the channel now; what went wrong, or None."""
    try:
        await webhooks.post(
            cipher().decrypt(endpoint.secret_encrypted.encode()).decode(),
            message(endpoint.kind, "ping", {}),
            None,
            "hello",
        )
    except webhooks.WebhookError as error:
        return f"{NAMES[endpoint.kind]} did not take the message: {error.message}"
    return None


async def settings(db: AsyncSession, actor: Actor, connection_id: int) -> schemas.AlertSettingsOut:
    from janus_api.developers.outbound import EVENTS
    from janus_api.plugins.service import get_plugin

    endpoint = await endpoint_of(db, await get_plugin(db, actor, connection_id))
    return schemas.AlertSettingsOut(
        events=_ordered(endpoint.events),
        choices=[schemas.AlertChoice(id=k, label=v) for k, v in EVENTS.items()],
    )


async def change(
    db: AsyncSession, actor: Actor, connection_id: int, data: schemas.AlertChangeInput, ip: str
) -> schemas.AlertSettingsOut:
    from janus_api.plugins.service import get_plugin

    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=True)
    endpoint = await endpoint_of(db, plugin, lock=True)
    endpoint.events = _ordered(list(data.events))
    record(
        db,
        "plugin.alerts_changed",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "events": ", ".join(endpoint.events)},
    )
    await db.flush()
    return await settings(db, actor, connection_id)


async def switch(db: AsyncSession, plugin: PluginConnection, on: bool, who: str) -> None:
    endpoint = await endpoint_of(db, plugin, lock=True)
    endpoint.status = "active" if on else "disabled"
    endpoint.failure_streak = 0
    endpoint.disabled_at = None if on else now()
    endpoint.disabled_reason = None if on else f"Disconnected by {who}."[:300]
    if on:
        plugin.last_error = plugin.last_error_at = None


async def test_checks(db: AsyncSession, plugin: PluginConnection) -> "list[TestCheck]":
    endpoint = await endpoint_of(db, plugin)
    if endpoint.status != "active":
        return [
            schemas.TestCheck(
                name="Alerts", ok=False, detail=endpoint.disabled_reason or "Switched off."
            )
        ]
    problem = await say_hello(endpoint)
    return [
        schemas.TestCheck(
            name="Alerts", ok=problem is None, detail=problem or "A test message is in the channel."
        )
    ]
