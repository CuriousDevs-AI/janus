"""Marketplace accounts: connecting them, their own intake URL, and how their leads are arriving.

Every marketplace account is a plugin connection with one inbound endpoint (a webhook source
whose preset is the plugin) and one marketplace_state row. Push, forwarded email and the pullers
all store leads through sources.ingest.store_event, so receipts, dedupe (the provider's own id),
routes per CRM, retries and the sync log are the same as for every other source.
"""

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser
from typing import Any
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now, random_token
from janus_api.org.service import lock_workspace
from janus_api.plugins import registry
from janus_api.plugins.marketplaces import indiamart, portals, schemas, tradeindia
from janus_api.plugins.marketplaces.common import Lead
from janus_api.plugins.marketplaces.models import MarketplaceState
from janus_api.plugins.models import PluginConnection
from janus_api.sources.models import SourceConnection
from janus_api.sources.presets import CANONICAL, MARKETPLACE_PRESETS

IST = ZoneInfo("Asia/Kolkata")
CANONICAL_MAPPING = [{"rawField": raw, "mapsTo": target} for raw, target in CANONICAL]
PULL = frozenset({"indiamart", "tradeindia"})
PUSH = frozenset(
    {
        "indiamart",
        "justdial",
        "sulekha",
        "99acres",
        "magicbricks",
        "housing",
        "shiksha",
        "collegedekho",
    }
)
EMAIL = frozenset(
    {
        "exportersindia",
        "sulekha",
        "99acres",
        "magicbricks",
        "housing",
        "shiksha",
        "collegedekho",
        "email_portal",
    }
)
GUIDED = PUSH - {"indiamart"}
MAX_BACKFILL = {"indiamart": 365, "tradeindia": 90}
MAX_PUSH = 256 * 1024
MAX_MAIL = 5 * 1024 * 1024


def intake_url(source: SourceConnection, secret: str) -> str:
    """The account's own address. Its token is part of the path, because neither IndiaMART nor
    JustDial can send a header; core/redact.py keeps it out of the logs."""
    base = str(get_settings().public_api_url).rstrip("/")
    return f"{base}/v1/ingest/marketplaces/{source.public_key}/{secret}"


def intake_base(source: SourceConnection) -> str:
    base = str(get_settings().public_api_url).rstrip("/")
    return f"{base}/v1/ingest/marketplaces/{source.public_key}/…"


def _encrypt(values: dict[str, str]) -> str:
    return cipher().encrypt(json.dumps(values).encode()).decode()


def credentials(plugin: PluginConnection) -> dict[str, str]:
    if not plugin.credentials_encrypted:
        return {}
    try:
        values = json.loads(cipher().decrypt(plugin.credentials_encrypted.encode()))
    except Exception:  # noqa: BLE001 - an old key or a broken value: treat as none.
        return {}
    return {str(k): str(v) for k, v in values.items()} if isinstance(values, dict) else {}


def _clean_credentials(plugin_key: str, data: schemas.Credentials) -> dict[str, str]:
    if plugin_key == "indiamart":
        key = (data.crmKey or "").strip()
        if key and not re.fullmatch(r"[A-Za-z0-9+/=_.-]{16,200}", key):
            raise ApiError(
                "invalid_key",
                "That does not look like an IndiaMART pull key. Copy it again from the email "
                "IndiaMART sent.",
                422,
            )
        return {"crm_key": key} if key else {}
    if plugin_key == "tradeindia":
        user_id = (data.userId or "").strip()
        profile_id = (data.profileId or "").strip()
        key = (data.key or "").strip()
        if not (user_id and profile_id and key):
            raise ApiError(
                "missing_credentials",
                "Paste the User ID, Profile ID and key from TradeIndia's My Inquiry API page.",
                422,
            )
        for value in (user_id, profile_id):
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", value):
                raise ApiError("invalid_key", "User ID and Profile ID are short codes.", 422)
        if not re.fullmatch(r"[A-Za-z0-9+/=_.-]{6,200}", key):
            raise ApiError("invalid_key", "That does not look like a TradeIndia key.", 422)
        return {"user_id": user_id, "profile_id": profile_id, "key": key}
    if data.crmKey or data.userId or data.profileId or data.key:
        raise ApiError("invalid_credentials", "This portal takes no keys.", 422)
    return {}


def _start_cursor(state: MarketplaceState, days: int) -> None:
    moment = now()
    state.backfill_from = moment - timedelta(days=days)
    if state.provider == "indiamart":
        state.cursor = {"at": state.backfill_from.isoformat()}
    else:
        state.cursor = {"day": state.backfill_from.astimezone(IST).date().isoformat(), "page": 1}


def _due_now(state: MarketplaceState) -> datetime:
    gap = indiamart.MIN_GAP if state.provider == "indiamart" else tradeindia.MIN_GAP
    moment = now()
    if state.blocked_until and state.blocked_until > moment:
        moment = state.blocked_until
    if state.last_call_at and state.last_call_at + gap > moment:
        moment = state.last_call_at + gap
    return moment


async def state_for(db: AsyncSession, plugin: PluginConnection) -> MarketplaceState:
    state = await db.scalar(
        select(MarketplaceState).where(
            MarketplaceState.tenant_id == plugin.tenant_id,
            MarketplaceState.connection_id == plugin.id,
        )
    )
    if state is None:
        state = MarketplaceState(
            tenant_id=plugin.tenant_id, connection_id=plugin.id, provider=plugin.plugin, cursor={}
        )
        db.add(state)
        await db.flush()
    return state


def guided_email(
    plugin_key: str, business: str, person: str, url: str | None
) -> schemas.GuidedEmail | None:
    if plugin_key not in GUIDED:
        return None
    name = portals.NAMES.get(plugin_key, plugin_key)
    address = url or "(make a new URL in Janus → Plugins and paste it here)"
    fields = (
        "leadid, name, mobile, email, city, area, category, date and time"
        if plugin_key == "justdial"
        else "the lead id, name, mobile, email, city or locality, and the property, project or "
        "course asked about"
    )
    body = (
        f"Hello,\n\n"
        f"We use Janus as our CRM and would like our {name} leads pushed to it in real time.\n\n"
        f"Please send each new lead for our account ({business}) to this URL:\n{address}\n\n"
        f"It accepts GET with query parameters, or POST as a form or JSON. Please include "
        f"{fields}. It answers HTTP 200 with the word RECEIVED for every lead, repeats too.\n\n"
        f"This URL is private to our account: please do not share it.\n\n"
        f"Kindly reply once the push is live so we can check the first lead.\n\n"
        f"Thank you,\n{person}\n{business}"
    )
    return schemas.GuidedEmail(
        subject=f"Please push our {name} leads to our CRM (Janus) – {business}",
        body=body,
    )


async def connect(
    db: AsyncSession, actor: Actor, data: schemas.ConnectInput, ip: str
) -> schemas.ConnectedOut:
    from janus_api.plugins.service import (
        adopt_source,
        connection_out,
        scope_of,
        validate_crm,
    )

    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    tenant = await lock_workspace(db, tenant_id, user_id, "sources:manage")
    spec = registry.get(data.plugin)
    if spec.key not in MARKETPLACE_PRESETS:
        raise ApiError("not_a_marketplace", "Connect this plugin with its own steps.", 422)
    availability, note = registry.availability(spec, get_settings())
    if availability != "available":
        raise ApiError("plugin_unavailable", note or f"{spec.name} cannot be connected yet.", 422)
    crm_id = await validate_crm(db, await scope_of(db, actor), data.crmId)
    values = _clean_credentials(spec.key, data.credentials or schemas.Credentials())
    days = min(data.backfillDays, MAX_BACKFILL.get(spec.key, 7))
    secret = random_token()
    label = (data.label or spec.name).strip()[:120] or spec.name
    source = SourceConnection(
        tenant_id=tenant_id,
        crm_id=None,
        name=label,
        description=spec.name,
        kind="webhook",
        preset=spec.key,
        field_mapping=CANONICAL_MAPPING,
        allowed_origins=[],
        event_id_field=None,
        public_key=random_token(),
        secret_encrypted=cipher().encrypt(secret.encode()).decode(),
        owner_id=user_id,
        status="connected",
    )
    db.add(source)
    await db.flush()
    plugin = await adopt_source(
        db, source, user_id=user_id, crm_id=crm_id, label=label, plugin_key=spec.key
    )
    plugin.config = {"backfill_days": days}
    if values:
        plugin.credentials_encrypted = _encrypt(values)
    state = MarketplaceState(
        tenant_id=tenant_id, connection_id=plugin.id, provider=spec.key, cursor={}
    )
    if values and spec.key in PULL:
        state.poll_enabled = True
        state.due_at = now()
        _start_cursor(state, days)
    db.add(state)
    record(
        db,
        "plugin.connected",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": spec.key, "crm_id": crm_id or 0},
    )
    await db.flush()
    out = await connection_out(db, actor, plugin.id)
    url = intake_url(source, secret) if spec.key in PUSH | EMAIL else None
    business = tenant.display_name or tenant.name
    return schemas.ConnectedOut(
        **out.model_dump(),
        secret=None,
        secretKind=None,
        callbackUrl=url,
        marketplace=await details(
            db, actor, plugin.id, url=url, business=business, person=actor.user.name or ""
        ),
    )


def _progress(state: MarketplaceState) -> tuple[datetime | None, int | None]:
    """Where the pull has reached, and how much of the backfill is done (percent)."""
    start = state.backfill_from
    if state.provider == "indiamart":
        raw = state.cursor.get("at")
        reached = datetime.fromisoformat(raw) if isinstance(raw, str) else None
    else:
        raw = state.cursor.get("day")
        reached = datetime.fromisoformat(raw).replace(tzinfo=IST) if isinstance(raw, str) else None
    if reached is None or start is None:
        return reached, None
    total = (now() - start).total_seconds()
    done = (reached - start).total_seconds()
    percent = 100 if total <= 0 else max(0, min(100, int(done * 100 / total)))
    return reached, percent


def warnings(plugin: PluginConnection, state: MarketplaceState | None) -> list[str]:
    """What needs the admin, in words; shared by the account's health and its details."""
    if plugin.status == "disconnected" or state is None:
        return []
    key = plugin.plugin
    notes: list[str] = []
    moment = now()
    if key == "indiamart":
        if state.pushed == 0 and not state.poll_enabled:
            notes.append(
                "Waiting for IndiaMART's first pushed lead: paste the URL in Lead Manager → "
                "Import/Export Leads → Push API and confirm the OTP."
            )
        if state.pushed and state.pull_only:
            since = (
                f" since {state.pushed_at.astimezone(IST):%d %b %H:%M}" if state.pushed_at else ""
            )
            notes.append(
                f"{state.pull_only} lead{'s' if state.pull_only != 1 else ''}{since} reached "
                "Janus only through the pull key. IndiaMART may have switched the push off (it "
                "does after 48 hours of failed deliveries): check Lead Manager → Push API and "
                "reactivate it."
            )
        if (
            state.poll_enabled
            and state.last_ok_at
            and moment - state.last_ok_at > timedelta(days=3)
        ):
            used = state.last_ok_at.astimezone(IST)
            expires = (state.last_ok_at + indiamart.KEY_UNUSED_EXPIRY).astimezone(IST)
            notes.append(
                f"Janus has not used the pull key since {used:%d %b}. IndiaMART expires a key "
                f"unused for 7 days (around {expires:%d %b})."
            )
    elif key in GUIDED and plugin.last_event_at is None and state.emails == 0:
        name = portals.NAMES.get(key, key)
        notes.append(
            f"Waiting for {name}'s first lead: send the setup email to your {name} account "
            "manager; their staff switch the push on."
            if key == "justdial"
            else f"Waiting for the first {name} lead: forward its enquiry emails here, or ask "
            f"your {name} account manager to push leads to this account's URL."
        )
    elif key in EMAIL and plugin.last_event_at is None:
        notes.append("Waiting for the first forwarded enquiry email.")
    if state.poll_problem:
        notes.append(state.poll_problem)
    if state.unmapped and state.unmapped_at and moment - state.unmapped_at < timedelta(days=7):
        notes.append(
            f"{state.unmapped} email{'s' if state.unmapped != 1 else ''} could not be read for "
            'certain and became leads marked "Check mapping" with the original text.'
        )
    return notes


async def health_notes(
    db: AsyncSession, tenant_id: int, plugins: list[PluginConnection]
) -> dict[int, list[str]]:
    ids = [p.id for p in plugins if p.plugin in MARKETPLACE_PRESETS]
    if not ids:
        return {}
    states = {
        s.connection_id: s
        for s in (
            await db.scalars(
                select(MarketplaceState).where(
                    MarketplaceState.tenant_id == tenant_id,
                    MarketplaceState.connection_id.in_(ids),
                )
            )
        ).all()
    }
    return {p.id: warnings(p, states.get(p.id)) for p in plugins if p.id in ids}


async def details(
    db: AsyncSession,
    actor: Actor,
    connection_id: int,
    *,
    url: str | None = None,
    business: str = "",
    person: str = "",
) -> schemas.MarketplaceOut:
    from janus_api.plugins.service import _sources, get_plugin

    plugin = await get_plugin(db, actor, connection_id)
    if plugin.plugin not in MARKETPLACE_PRESETS:
        raise ApiError("not_a_marketplace", "This is not a marketplace account.", 422)
    state = await state_for(db, plugin)
    sources = await _sources(db, plugin)
    source = sources[0] if sources else None
    if not business:
        from janus_api.org.models import Tenant

        tenant = await db.get(Tenant, plugin.tenant_id)
        business = (tenant.display_name or tenant.name) if tenant else ""
    reached, percent = _progress(state)
    creds = credentials(plugin)
    key = plugin.plugin
    key_hint = None
    if key == "indiamart" and creds.get("crm_key"):
        key_hint = "…" + creds["crm_key"][-4:]
    elif key == "tradeindia" and creds:
        key_hint = f"User ID {creds.get('user_id', '')}, Profile ID {creds.get('profile_id', '')}"
    return schemas.MarketplaceOut(
        connectionId=str(plugin.id),
        plugin=key,
        push=key in PUSH,
        email=key in EMAIL,
        pull=key in PULL,
        guided=key in GUIDED,
        intakeUrl=url,
        intakeHint=intake_base(source) if source and key in PUSH | EMAIL else None,
        guidedEmail=guided_email(key, business, person, url),
        keyHint=key_hint,
        pollEnabled=state.poll_enabled,
        lastCallAt=state.last_call_at,
        lastOkAt=state.last_ok_at,
        nextAt=state.due_at if state.poll_enabled else None,
        blockedUntil=state.blocked_until
        if state.blocked_until and state.blocked_until > now()
        else None,
        problem=state.poll_problem,
        backfillFrom=state.backfill_from,
        reachedAt=reached,
        backfillPercent=percent,
        keyAliveUntil=state.last_ok_at + indiamart.KEY_UNUSED_EXPIRY
        if key == "indiamart" and state.last_ok_at
        else None,
        pulled=state.pulled,
        pullOnly=state.pull_only,
        pushed=state.pushed,
        pushedAt=state.pushed_at,
        emails=state.emails,
        emailedAt=state.emailed_at,
        unmapped=state.unmapped,
        maxBackfillDays=MAX_BACKFILL.get(key),
        warnings=warnings(plugin, state),
    )


async def _pull_account(
    db: AsyncSession, actor: Actor, connection_id: int
) -> tuple[PluginConnection, MarketplaceState]:
    from janus_api.plugins.service import get_plugin

    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=True)
    if plugin.plugin not in PULL:
        raise ApiError("no_pull", "This account has no key to fetch with.", 422)
    return plugin, await state_for(db, plugin)


async def set_credentials(
    db: AsyncSession, actor: Actor, connection_id: int, data: schemas.CredentialsInput, ip: str
) -> schemas.MarketplaceOut:
    plugin, state = await _pull_account(db, actor, connection_id)
    values = _clean_credentials(plugin.plugin, data.credentials)
    old_problem = state.poll_problem
    plugin.credentials_encrypted = _encrypt(values) if values else None
    plugin.updated_at = now()
    state.poll_problem = None
    state.failures = 0
    if values:
        if not state.poll_enabled or data.backfillDays is not None or not state.cursor:
            days = min(
                data.backfillDays
                if data.backfillDays is not None
                else int(str((plugin.config or {}).get("backfill_days", 7))),
                MAX_BACKFILL[plugin.plugin],
            )
            _start_cursor(state, days)
        state.poll_enabled = True
        state.due_at = _due_now(state)
    else:
        state.poll_enabled = False
        state.due_at = None
    if old_problem and plugin.last_error == old_problem:
        plugin.last_error = None
    record(
        db,
        "plugin.credentials_changed",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": plugin.plugin, "removed": not values},
    )
    await db.flush()
    return await details(db, actor, plugin.id)


async def fetch_now(
    db: AsyncSession, actor: Actor, connection_id: int, data: schemas.FetchInput
) -> schemas.MarketplaceOut:
    """Asks the worker to fetch at the next moment the provider's limits allow; never calls the
    provider from the request, so the rate limits are kept in one place."""
    plugin, state = await _pull_account(db, actor, connection_id)
    if not state.poll_enabled:
        raise ApiError("no_key", "Paste the key first.", 422)
    if data.backfillDays is not None:
        _start_cursor(state, min(data.backfillDays, MAX_BACKFILL[plugin.plugin]))
    state.due_at = _due_now(state)
    await db.flush()
    return await details(db, actor, plugin.id)


# ── Receiving ────────────────────────────────────────────────────────────────────────────────


async def _read(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise ApiError("payload_too_large", "That is too large to be one enquiry.", 413)
    return bytes(body)


def _is_mail(content_type: str, body: bytes) -> bool:
    kind = content_type.split(";")[0].strip().casefold()
    if kind in ("message/rfc822", "multipart/mixed", "multipart/alternative"):
        return True
    if "json" in kind:
        head = body[:4000]
        return b'"MessageID"' in head or b'"FromFull"' in head or b'"TextBody"' in head
    if kind in ("text/plain", "application/octet-stream", ""):
        return bool(
            re.match(
                rb"(?i)(received|return-path|delivered-to|from|mime-version|message-id):", body
            )
        )
    return False


def mail_from(body: bytes, content_type: str) -> portals.Mail:
    """Sender, subject and the whole text of a forwarded enquiry (quoted parts kept: a forwarded
    portal mail sits below the forwarding marker)."""
    from janus_api.whatsapp.providers import email as email_provider

    parsed = email_provider.parse(body, content_type)
    if "json" in content_type:
        data: dict[str, Any] = json.loads(body)
        full = str(data.get("TextBody") or "")
        if not full.strip() and data.get("HtmlBody"):
            full = _html(str(data["HtmlBody"]))
    else:
        message = BytesParser(policy=policy.default).parsebytes(body)
        plain = message.get_body(preferencelist=("plain",))
        html = message.get_body(preferencelist=("html",))
        full = str(plain.get_content()) if plain is not None else ""
        if not full.strip() and html is not None:
            full = _html(str(html.get_content()))
    return portals.Mail(
        sender=parsed.sender,
        subject=parsed.subject,
        text=(full or parsed.text)[:20000],
        message_id=parsed.message_id,
        sent_at=parsed.sent_at,
    )


def _html(html: str) -> str:
    from janus_api.whatsapp.providers.email import html_to_text

    return html_to_text(re.sub(r"(?i)</t[dh]>", "\n", html))


def _form(body: bytes) -> dict[str, object]:
    try:
        pairs = parse_qsl(
            body.decode("utf-8"), keep_blank_values=True, errors="strict", max_num_fields=100
        )
    except ValueError as error:
        raise ApiError(
            "invalid_payload", "Send the lead as a form, JSON or query string.", 422
        ) from error
    return dict(pairs)


def _records(request: Request, body: bytes) -> list[dict[str, object]]:
    if request.method == "GET":
        if len(request.scope.get("query_string", b"")) > MAX_PUSH:
            raise ApiError("payload_too_large", "That is too large to be one enquiry.", 413)
        return [dict(request.query_params.items())]
    kind = request.headers.get("content-type", "").split(";")[0].strip().casefold()
    if "json" in kind or body[:1] in (b"{", b"["):
        from janus_api.sources.ingest import parse_json

        stripped = body.strip()
        if stripped[:1] == b"[":
            wrapped = parse_json(b'{"items":' + stripped + b"}")
            items = wrapped.get("items")
            return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []
        payload = parse_json(body)
        for key in ("leads", "data", "items"):
            listed = payload.get(key)
            if isinstance(listed, list):
                return [i for i in listed if isinstance(i, dict)]
        return [payload]
    return [_form(body)] if body else [dict(request.query_params.items())]


async def receive(db: AsyncSession, public_key: str, token: str, request: Request) -> Response:
    from janus_api.sources.ingest import resolve_connection, store_event
    from janus_api.sources.service import webhook_secret

    connection = await resolve_connection(db, public_key, "webhook")
    if connection.preset not in MARKETPLACE_PRESETS or connection.plugin_connection_id is None:
        raise ApiError("not_found", "Source not found.", 404)
    secret = webhook_secret(connection)
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", token) or not hmac.compare_digest(
        token.encode(), secret.encode()
    ):
        raise ApiError("invalid_signature", "Invalid webhook authentication.", 401)
    provider = connection.preset
    plugin = await db.get(PluginConnection, connection.plugin_connection_id)
    if plugin is None:
        raise ApiError("not_found", "Source not found.", 404)
    state = await state_for(db, plugin)
    spec = registry.get(provider)
    content_type = request.headers.get("content-type", "")
    body = await _read(request, MAX_MAIL if provider in EMAIL else MAX_PUSH)
    leads: list[tuple[Lead, str]] = []
    via = "push"
    if provider in EMAIL and request.method == "POST" and _is_mail(content_type, body):
        via = "email"
        mail = mail_from(body, content_type)
        lead = portals.read_email(provider, mail)
        leads.append((lead, portals.email_key(provider, lead, mail)))
    elif provider == "indiamart":
        if request.method != "POST":
            return PlainTextResponse("Janus is ready for IndiaMART's Push API.")
        from janus_api.sources.ingest import parse_json

        try:
            rows = indiamart.unwrap_push(parse_json(body))
        except ApiError:
            # A refusal would only make IndiaMART retry the same bytes for 48 hours and then
            # switch the push off; say it on the account instead.
            rows = []
            plugin.last_error = "IndiaMART sent a push Janus could not read (not JSON)."
            plugin.last_error_at = now()
        for row in rows:
            lead = indiamart.read(row)
            leads.append(
                (lead, "indiamart:" + hashlib.sha256(lead.provider_id.encode()).hexdigest())
            )
    elif provider in PUSH:
        for row in _records(request, body)[:100]:
            if not any(str(v).strip() for v in row.values()):
                continue
            lead = portals.read_push(provider, row)
            leads.append((lead, portals.push_key(provider, lead)))
    else:
        raise ApiError(
            "forward_emails_only",
            f"This address takes {spec.name}'s enquiry emails, forwarded as they are.",
            415,
        )
    stored = 0
    for lead, key in leads:
        payload = lead.payload(spec.name)
        receipt = await store_event(
            db,
            connection,
            payload,
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode(),
            key,
            strict_payload=False,
        )
        stored += 0 if receipt.duplicate else 1
        if via == "email" and lead.check_mapping and not receipt.duplicate:
            state.unmapped += 1
            state.unmapped_at = now()
    moment = now()
    if via == "email":
        state.emails += stored
        state.emailed_at = moment if leads else state.emailed_at
    elif leads:
        state.pushed += stored
        state.pushed_at = moment
        state.pull_only = 0  # The push is delivering again.
    if provider == "indiamart":
        # IndiaMART counts only HTTP 200 as delivered (anything else is retried).
        return JSONResponse({"CODE": 200, "STATUS": "SUCCESS", "received": stored})
    if via == "email":
        return JSONResponse({"received": stored}, status_code=200)
    return PlainTextResponse("RECEIVED")
