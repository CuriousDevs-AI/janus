"""Connected accounts (Business Management → Plugins) and their routes (each workspace's switches).

Managing connections and switching routes both need sources:manage (owners and admins) with a
verified email, as lead sources always have. A later role may be given the route switches for its
own CRM only (a CRM admin); the checks are kept apart below so that is one change.
"""

from datetime import timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Date, and_, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.models import DetailValue
from janus_api.audit.service import record
from janus_api.auth.models import User
from janus_api.auth.service import Actor
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now, random_token
from janus_api.crm.crm_access import CrmScope, crm_scope
from janus_api.crm.models import CrmWorkspace, Lead
from janus_api.developers.models import WebhookDelivery, WebhookEndpoint
from janus_api.org.models import Membership
from janus_api.org.service import active_member, lock_workspace
from janus_api.plugins import alerts, registry, schemas, words
from janus_api.plugins.catalog import CATEGORIES, Plugin
from janus_api.plugins.models import PluginConnection, PluginRoute
from janus_api.plugins.providers import forms_family, payments
from janus_api.plugins.providers.stores import STORES
from janus_api.sources.ingest import OWN_RECEIVER
from janus_api.sources.models import IngestReceipt, RawEvent, SourceConnection
from janus_api.sources.presets import CANONICAL, MARKETPLACE_PRESETS, PRESETS, TOKEN_IN_URL
from janus_api.whatsapp.models import WhatsAppConnection

LEAD_ENDPOINTS = {"webhook", "embed", "api_key", "csv"}
# A chat channel's plugin, by the channel of its number or inbox.
CHAT_PLUGIN = {"email": "email_inbox", "messenger": "messenger", "instagram": "instagram_dm"}
# Plugins connected with Facebook Login for Business (plugins/meta_service.py).
META_PLUGINS = {"meta_lead_ads", "messenger", "instagram_dm"}
# Webhooks the provider signs with a key both sides hold. Shopify and Cashfree make that key, so
# it is pasted into Janus after connecting; the others are given Janus's.
SIGNED = STORES | set(payments.GATEWAYS)
KEY_FROM_PROVIDER = {"shopify", "cashfree"}
CANONICAL_MAPPING = [{"rawField": raw, "mapsTo": target} for raw, target in CANONICAL]


def plugin_key_for(source: SourceConnection, number: WhatsAppConnection | None = None) -> str:
    """Which plugin an inbound endpoint is (the same rule the 0152 backfill used)."""
    if source.kind == "embed":
        return "website_form"
    if source.kind == "api_key":
        return "rest_api"
    if source.kind == "csv":
        return "csv_import"
    if source.kind == "oauth":
        return CHAT_PLUGIN.get(number.channel if number is not None else "", "whatsapp")
    if source.preset == "custom":
        return "webhook"
    if source.preset == "google_ads_lead_form":
        return "google_ads"
    return source.preset


# ── Linking endpoints to accounts (called wherever an endpoint is created) ──────────────────


async def adopt_source(
    db: AsyncSession,
    source: SourceConnection,
    *,
    user_id: int | None,
    crm_id: int | None,
    label: str | None = None,
    plugin_key: str | None = None,
    enabled: bool = True,
) -> PluginConnection:
    """The account and first route for a new endpoint. Its CRM moves to the route."""
    key = plugin_key or plugin_key_for(source)
    spec = registry.PLUGINS.get(key)
    plugin = PluginConnection(
        tenant_id=source.tenant_id,
        plugin=key,
        label=(label or source.name)[:120],
        status="connected" if source.status == "connected" else "needs_attention",
        config={},
        created_by=user_id,
    )
    db.add(plugin)
    await db.flush()
    source.plugin_connection_id = plugin.id
    if key in payments.GATEWAYS:
        await db.flush()
        return plugin  # Payments go to the books: there is no CRM to switch it on for.
    db.add(
        PluginRoute(
            tenant_id=source.tenant_id,
            connection_id=plugin.id,
            workspace="crm_sales",
            crm_id=crm_id if crm_id is not None else await _default_crm(db, source.tenant_id),
            enabled=enabled,
            owner_rule="crm_rule",
            owner_rules={"userId": user_id} if user_id else {},
            repeat_mode=spec.repeat_default if spec else "new_lead",
            field_mapping=None,
            filter=[],
            created_by=user_id,
        )
    )
    await db.flush()
    return plugin


async def adopt_number(
    db: AsyncSession, row: WhatsAppConnection, source: SourceConnection, user_id: int | None
) -> None:
    """A new number or inbox becomes an account with its one route (its CRM)."""
    if row.plugin_connection_id is not None:
        return
    plugin = await adopt_source(
        db,
        source,
        user_id=user_id,
        crm_id=row.crm_id,
        label=row.label or row.display_phone or source.name,
        plugin_key=CHAT_PLUGIN.get(row.channel, "whatsapp"),
    )
    row.plugin_connection_id = plugin.id
    route = await _first_route(db, plugin.id)
    if route is not None and row.crm_id is None:
        row.crm_id = route.crm_id


async def sync_number(db: AsyncSession, row: WhatsAppConnection) -> None:
    """After a number's own settings change (label, CRM, status), its account follows."""
    if row.plugin_connection_id is None:
        return
    plugin = await db.get(PluginConnection, row.plugin_connection_id)
    if plugin is None:
        return
    plugin.label = (row.label or row.display_phone or plugin.label)[:120]
    route = await _first_route(db, plugin.id)
    if route is not None and route.crm_id != row.crm_id:
        route.crm_id = row.crm_id
        route.updated_at = now()
    source = await db.get(SourceConnection, row.connection_id)
    if source is not None:
        before = plugin.status
        plugin.status = _status_from_source(source.status, chat=True)
        if before == "needs_attention" and plugin.status == "connected":
            plugin.last_error = plugin.last_error_at = None  # What was wrong is over.
    plugin.updated_at = now()


async def sync_source(db: AsyncSession, source: SourceConnection, crm_id: int | None) -> None:
    """The old /v1/sources settings (CRM, mapping, status) mirrored onto the account and its
    first route, for clients that still use them."""
    if source.plugin_connection_id is None:
        await adopt_source(db, source, user_id=source.owner_id, crm_id=crm_id)
        return
    plugin = await db.get(PluginConnection, source.plugin_connection_id)
    if plugin is None:
        return
    plugin.label = source.name[:120]
    plugin.status = _status_from_source(source.status, chat=False)
    route = await _first_route(db, plugin.id)
    if route is not None:
        route.crm_id = crm_id if crm_id is not None else route.crm_id
        if source.kind != "csv":
            route.field_mapping = list(source.field_mapping)
        route.updated_at = now()


def _status_from_source(status: str, *, chat: bool) -> str:
    if status == "connected":
        return "connected"
    if status == "available" and chat:
        return "needs_attention"
    return "disconnected"


async def _default_crm(db: AsyncSession, tenant_id: int) -> int | None:
    crm_id: int | None = await db.scalar(
        select(CrmWorkspace.id)
        .where(CrmWorkspace.tenant_id == tenant_id, CrmWorkspace.is_default.is_(True))
        .limit(1)
    )
    return crm_id


async def _first_route(db: AsyncSession, connection_id: int) -> PluginRoute | None:
    route: PluginRoute | None = await db.scalar(
        select(PluginRoute)
        .where(PluginRoute.connection_id == connection_id)
        .order_by(PluginRoute.id)
        .limit(1)
    )
    return route


# ── Catalogue ─────────────────────────────────────────────────────────────────────────────────


def plugin_out(spec: Plugin, connections: int = 0) -> schemas.PluginOut:
    settings = get_settings()
    availability, note = registry.availability(spec, settings)
    gaps = registry.method_gaps(spec, settings)
    return schemas.PluginOut(
        key=spec.key,
        name=spec.name,
        category=spec.category,
        summary=spec.summary,
        plugAndPlay=spec.plug_and_play,
        india=spec.india,
        availability=availability,
        availabilityNote=note,
        methods=[
            schemas.MethodOut(
                method=method,
                available=spec.stage == "built" and method not in gaps,
                reason=gaps.get(method)
                or (None if spec.stage == "built" else note or "Coming next"),
            )
            for method in spec.methods
        ],
        workspaces=list(spec.workspaces),
        singleRoute=spec.single_route,
        repeatDefault=spec.repeat_default,
        fields=[
            schemas.FieldOut(
                key=f.key,
                label=f.label,
                kind=f.kind,
                required=f.required,
                help=f.help,
                placeholder=f.placeholder,
            )
            for f in spec.fields
        ],
        steps=list(spec.steps),
        note=spec.note,
        docsUrl=spec.docs_url,
        page=spec.page,
        connections=connections,
    )


async def catalog(db: AsyncSession, tenant_id: int) -> list[schemas.CategoryOut]:
    counts: dict[str, int] = dict(
        (
            await db.execute(
                select(PluginConnection.plugin, func.count())
                .where(
                    PluginConnection.tenant_id == tenant_id,
                    PluginConnection.status != "disconnected",
                )
                .group_by(PluginConnection.plugin)
            )
        )
        .tuples()
        .all()
    )
    grouped: dict[str, list[schemas.PluginOut]] = {name: [] for name in CATEGORIES}
    for spec in registry.PLUGINS.values():
        grouped[spec.category].append(plugin_out(spec, int(counts.get(spec.key, 0))))
    return [
        schemas.CategoryOut(name=name, plugins=plugins)
        for name, plugins in grouped.items()
        if plugins
    ]


# ── Who may see and change them ───────────────────────────────────────────────────────────────


async def scope_of(db: AsyncSession, actor: Actor, crm_id: int | None = None) -> CrmScope:
    """The CRM workspaces whose switches this person may use: the same rule as its web forms."""
    return await crm_scope(db, actor.session.tenant_id, actor.user.id, actor.permissions, crm_id)


def _visible(scope: CrmScope) -> list[Any]:
    """Accounts that feed a workspace in scope. One that feeds none (an importer, an account
    whose last switch was removed) belongs to the whole company."""
    inside = scope.workspace(PluginRoute.crm_id)
    if not inside:
        return []
    routes = select(PluginRoute.id).where(PluginRoute.connection_id == PluginConnection.id)
    return [or_(routes.where(*inside).exists(), ~routes.exists())]


def events_in(scope: CrmScope) -> list[Any]:
    """Events filed in a workspace in scope (where their lead is now), and those filed in none.
    The query joins Lead."""
    inside = scope.workspace(func.coalesce(Lead.crm_id, RawEvent.crm_id))
    return [or_(RawEvent.result == "not_routed", *inside)] if inside else []


def sources_in(scope: CrmScope) -> list[Any]:
    """Endpoints (/v1/sources) whose account is in scope: the accounts list's rule. One not
    linked to an account yet follows its own CRM."""
    inside = _visible(scope)
    if not inside:
        return []
    account = select(PluginConnection.id).where(
        PluginConnection.id == SourceConnection.plugin_connection_id, *inside
    )
    return [
        or_(
            account.exists(),
            and_(
                SourceConnection.plugin_connection_id.is_(None),
                *scope.workspace(SourceConnection.crm_id),
            ),
        )
    ]


async def get_source(
    db: AsyncSession, actor: Actor, source_id: int, *, change: bool = False
) -> SourceConnection:
    """An endpoint by id, found as its account is (`get_plugin`). Pass `change` before changing
    it: its account may feed workspaces the person is not in."""
    scope = await scope_of(db, actor)
    source = await db.scalar(
        select(SourceConnection).where(
            SourceConnection.tenant_id == scope.tenant_id,
            SourceConnection.id == source_id,
            # The hidden source behind leads typed in by hand is Janus's own, not a connection.
            SourceConnection.kind != "manual",
            *sources_in(scope),
        )
    )
    if source is None:
        raise ApiError("not_found", "Source connection not found.", 404)
    if change and source.plugin_connection_id is not None:
        await check_changeable(db, scope, source.plugin_connection_id)
    return source


async def _routes_in(db: AsyncSession, scope: CrmScope, connection_ids: list[int]) -> set[int]:
    """These accounts' switches for the workspaces in scope."""
    return set(
        (
            await db.scalars(
                select(PluginRoute.id).where(
                    PluginRoute.connection_id.in_(connection_ids),
                    *scope.workspace(PluginRoute.crm_id),
                )
            )
        ).all()
    )


async def check_changeable(db: AsyncSession, scope: CrmScope, connection_id: int) -> None:
    """A change to an account reaches every workspace it feeds, so it takes all of them."""
    outside = await db.scalar(
        select(PluginRoute.id)
        .where(
            PluginRoute.connection_id == connection_id,
            PluginRoute.id.not_in(await _routes_in(db, scope, [connection_id])),
        )
        .limit(1)
    )
    if outside is not None:
        raise ApiError(
            "shared_connection",
            "This account feeds a CRM workspace you are not in. Ask an owner or admin to "
            "change it.",
            403,
        )


async def check_number(db: AsyncSession, actor: Actor, key: str) -> None:
    """Connecting a number or inbox again changes the account it already has; a new one files
    its chats in the default CRM."""
    scope = await scope_of(db, actor)
    number = await db.scalar(
        select(WhatsAppConnection).where(
            WhatsAppConnection.tenant_id == scope.tenant_id,
            WhatsAppConnection.phone_number_id == key,
        )
    )
    if number is not None and number.plugin_connection_id is not None:
        await check_changeable(db, scope, number.plugin_connection_id)
    else:
        await validate_crm(db, scope, number.crm_id if number is not None else None)


# ── Connections ───────────────────────────────────────────────────────────────────────────────


async def _crm_names(db: AsyncSession, tenant_id: int) -> tuple[dict[int, str], str]:
    rows = (
        await db.execute(
            select(CrmWorkspace.id, CrmWorkspace.name, CrmWorkspace.is_default).where(
                CrmWorkspace.tenant_id == tenant_id
            )
        )
    ).all()
    default = next((name for _, name, is_default in rows if is_default), "Sales")
    return {crm_id: name for crm_id, name, _ in rows}, default


def _crm_label(crm_id: int | None, names: dict[int, str], default: str) -> str:
    if crm_id is None:
        return f"{default} (default CRM)"
    return names.get(crm_id, "A CRM that was removed")


async def _stats(
    db: AsyncSession, scope: CrmScope, source_ids: list[int]
) -> dict[int, dict[str, Any]]:
    """Per endpoint: events in the last 7 days, failures, not routed, leads made."""
    if not source_ids:
        return {}
    tenant_id = scope.tenant_id
    since = now() - timedelta(days=7)
    joined = and_(
        RawEvent.receipt_id == IngestReceipt.id,
        RawEvent.received_day == IngestReceipt.received_day,
    )
    rows = (
        await db.execute(
            select(
                IngestReceipt.connection_id,
                func.count().filter(RawEvent.received_at >= since),
                func.count().filter(RawEvent.received_at >= since, RawEvent.status == "failed"),
                func.count().filter(RawEvent.received_at >= since, RawEvent.result == "not_routed"),
            )
            .join(RawEvent, joined)
            .outerjoin(Lead, and_(Lead.id == RawEvent.lead_id, Lead.tenant_id == tenant_id))
            .where(
                IngestReceipt.tenant_id == tenant_id,
                IngestReceipt.connection_id.in_(source_ids),
                RawEvent.received_day >= cast(since, Date),
                *events_in(scope),
            )
            .group_by(IngestReceipt.connection_id)
        )
    ).all()
    stats: dict[int, dict[str, Any]] = {
        sid: {"received": 0, "failed": 0, "not_routed": 0, "leads": 0} for sid in source_ids
    }
    for sid, received, failed, not_routed in rows:
        stats[sid].update(received=received, failed=failed, not_routed=not_routed)
    leads = (
        await db.execute(
            select(IngestReceipt.connection_id, func.count(Lead.id))
            .join(Lead, Lead.receipt_id == IngestReceipt.id)
            .where(
                IngestReceipt.tenant_id == tenant_id,
                Lead.tenant_id == tenant_id,
                IngestReceipt.connection_id.in_(source_ids),
                *scope.workspace(Lead.crm_id),
            )
            .group_by(IngestReceipt.connection_id)
        )
    ).all()
    for sid, count in leads:
        stats[sid]["leads"] = count
    return stats


def _health(
    plugin: PluginConnection,
    spec: Plugin | None,
    sources: list[SourceConnection],
    number: WhatsAppConnection | None,
    routes: list[PluginRoute],
    stat: dict[str, Any],
    alert: tuple[WebhookEndpoint, WebhookDelivery | None] | None = None,
) -> tuple[str, str]:
    if plugin.status == "disconnected" or (
        sources and all(s.status == "disconnected" for s in sources)
    ):
        return "disconnected", "Disconnected: nothing is received. Reconnect it to start again."
    if alert is not None:
        endpoint, last = alert
        if endpoint.status != "active":
            return "needs_attention", endpoint.disabled_reason or "Switched off."
        if last is not None and last.status == "failed":
            return "needs_attention", last.last_error or "The last alert was not delivered."
        return "connected", "Working." if last else "Connected. No alert sent yet."
    reasons: list[str] = []
    if (plugin.config or {}).get("awaiting_key"):
        reasons.append(f"Paste the key from {spec.name if spec else 'the provider'} to finish.")
    pulled = number is not None and (number.provider_config or {}).get("email_provider") in {
        "imap_smtp",
        "microsoft",
        "gmail",
    }
    if pulled and plugin.status == "needs_attention":
        reasons.append(plugin.last_error or "Janus cannot read this inbox: check its sign-in.")
    elif number is not None and number.channel in {"messenger", "instagram"}:
        if plugin.status != "connected":
            reasons.append(plugin.last_error or "Connect with Facebook again.")
    elif number is not None and (
        number.webhook_verified_at is None or plugin.status != "connected"
    ):
        reasons.append(
            plugin.last_error
            if number.channel == "whatsapp" and number.webhook_verified_at and plugin.last_error
            else "Waiting for the provider's first check: finish the webhook step for this number."
            if number.channel == "whatsapp"
            else "Waiting for the first forwarded email: set the forward in your mailbox."
        )
    elif plugin.status == "needs_attention":
        reasons.append(
            forms_family.attention_words(plugin) or plugin.last_error or "Needs attention."
        )
    if plugin.token_expires_at is not None:
        if plugin.token_expires_at <= now():
            reasons.append("The sign-in has expired: connect it again.")
        elif plugin.token_expires_at <= now() + timedelta(days=7):
            reasons.append(
                f"The sign-in expires on {plugin.token_expires_at:%d %b}: connect it again "
                "before then."
            )
    if stat.get("failed"):
        reasons.append(
            f"{stat['failed']} failed in the last 7 days"
            + (f": {plugin.last_error}" if plugin.last_error else ".")
        )
    single = bool(spec and spec.single_route)
    if spec is not None and not spec.routable:
        pass  # an importer is not switched on per CRM
    elif not single and not any(r.enabled for r in routes):
        reasons.append("Not switched on in any CRM yet.")
    elif stat.get("not_routed"):
        reasons.append(
            f"{stat['not_routed']} arrived in the last 7 days that no CRM was switched on for."
        )
    if reasons:
        return "needs_attention", " ".join(reasons)
    if plugin.last_event_at is None:
        return "connected", "Connected. Nothing received yet."
    return "connected", "Working."


def _endpoint(
    source: SourceConnection, plugin: PluginConnection | None = None
) -> schemas.EndpointOut:
    base = str(get_settings().public_api_url).rstrip("/")
    path = {
        "webhook": "webhooks",
        "embed": "forms",
        "api_key": "api",
        "oauth": "whatsapp",
    }.get(source.kind)
    if source.preset == "meta_lead_ads":
        # Janus's own Meta app receives these leads: nothing to paste anywhere.
        path = None
    if source.kind == "webhook" and source.preset in MARKETPLACE_PRESETS:
        from janus_api.plugins.marketplaces.service import intake_base

        # Its own intake (plugins/marketplaces); the token is in the path, shown once.
        return schemas.EndpointOut(
            sourceId=str(source.id),
            kind=source.kind,
            preset=source.preset,
            ingestUrl=intake_base(source),
            auth="url_token",
        )
    if source.kind == "webhook" and (source.preset in OWN_RECEIVER or path is None):
        # Janus reads the sheet itself, registered its own signed webhook, or its own Meta app
        # receives them: nothing to paste.
        auth = "provider"
    elif source.kind == "webhook":
        auth = (
            "hmac"
            if source.preset == "custom"
            else "google_key"
            if source.preset == "google_ads_lead_form"
            else "url_token"
            if source.preset in TOKEN_IN_URL
            else "signed"
            if source.preset in SIGNED
            else "header"
        )
    else:
        auth = {"embed": "origin", "api_key": "api_key", "csv": "upload"}.get(
            source.kind, "provider"
        )
    return schemas.EndpointOut(
        sourceId=str(source.id),
        kind=source.kind,
        preset=source.preset,
        ingestUrl=f"{base}/v1/ingest/{path}/{source.public_key}"
        if path and source.preset not in OWN_RECEIVER
        else None,
        auth=auth,
        headerName="X-Janus-Token" if auth == "header" else None,
        allowedOrigins=list(source.allowed_origins or []),
        keyFromProvider=source.preset in KEY_FROM_PROVIDER,
        keySaved=not (plugin is not None and (plugin.config or {}).get("awaiting_key")),
    )


async def _connection_rows(
    db: AsyncSession, scope: CrmScope, connection_id: int | None = None
) -> list[schemas.ConnectionOut]:
    tenant_id = scope.tenant_id
    query = select(PluginConnection).where(
        PluginConnection.tenant_id == tenant_id, *_visible(scope)
    )
    if connection_id is not None:
        query = query.where(PluginConnection.id == connection_id)
    plugins = list((await db.scalars(query.order_by(PluginConnection.id))).all())
    if not plugins:
        return []
    ids = [p.id for p in plugins]
    sources = list(
        (
            await db.scalars(
                select(SourceConnection).where(
                    SourceConnection.tenant_id == tenant_id,
                    SourceConnection.plugin_connection_id.in_(ids),
                )
            )
        ).all()
    )
    numbers = {
        n.plugin_connection_id: n
        for n in (
            await db.scalars(
                select(WhatsAppConnection).where(
                    WhatsAppConnection.tenant_id == tenant_id,
                    WhatsAppConnection.plugin_connection_id.in_(ids),
                )
            )
        ).all()
    }
    routes = list(
        (
            await db.scalars(
                select(PluginRoute)
                .where(PluginRoute.tenant_id == tenant_id, PluginRoute.connection_id.in_(ids))
                .order_by(PluginRoute.id)
            )
        ).all()
    )
    shown = await _routes_in(db, scope, ids)
    names, default = await _crm_names(db, tenant_id)
    stats = await _stats(db, scope, [s.id for s in sources])
    from janus_api.plugins.marketplaces.service import health_notes

    notes = await health_notes(db, tenant_id, plugins)
    alerting = await alerts.latest(db, tenant_id, plugins)
    out = []
    for plugin in plugins:
        spec = registry.PLUGINS.get(plugin.plugin)
        mine = [s for s in sources if s.plugin_connection_id == plugin.id]
        own_routes = [r for r in routes if r.connection_id == plugin.id]
        stat = {"received": 0, "failed": 0, "not_routed": 0, "leads": 0}
        for s in mine:
            for key, value in stats.get(s.id, {}).items():
                stat[key] += value
        number = numbers.get(plugin.id)
        health, reason = _health(
            plugin, spec, mine, number, own_routes, stat, alerting.get(plugin.id)
        )
        if notes.get(plugin.id) and health != "disconnected":
            # What the provider's own rules need from the admin (marketplaces).
            earlier = reason if health == "needs_attention" else ""
            health, reason = "needs_attention", " ".join([earlier, *notes[plugin.id]]).strip()
        out.append(
            schemas.ConnectionOut(
                id=str(plugin.id),
                plugin=plugin.plugin,
                pluginName=spec.name if spec else plugin.plugin,
                category=spec.category if spec else "Automation tools",
                label=plugin.label,
                status=plugin.status,
                health=health,
                healthReason=reason,
                lastEventAt=plugin.last_event_at
                or max((s.last_event_at for s in mine if s.last_event_at), default=None),
                lastError=plugin.last_error,
                lastErrorAt=plugin.last_error_at,
                tokenExpiresAt=plugin.token_expires_at,
                createdAt=plugin.created_at,
                endpoint=_endpoint(mine[0], plugin) if mine else None,
                numberId=str(number.connection_id) if number else None,
                singleRoute=bool(spec and spec.single_route),
                routes=[
                    schemas.RouteBrief(
                        id=str(r.id),
                        crmId=str(r.crm_id) if r.crm_id else None,
                        crmName=_crm_label(r.crm_id, names, default),
                        enabled=r.enabled,
                    )
                    for r in own_routes
                    if r.id in shown
                ],
                received7d=stat["received"],
                failed7d=stat["failed"],
                leads=stat["leads"],
            )
        )
    return out


async def list_connections(
    db: AsyncSession, actor: Actor, plugin: str | None = None
) -> list[schemas.ConnectionOut]:
    rows = await _connection_rows(db, await scope_of(db, actor))
    return [r for r in rows if plugin is None or r.plugin == plugin]


async def get_plugin(
    db: AsyncSession, actor: Actor, connection_id: int, *, change: bool = False
) -> PluginConnection:
    """An account by id, found as the list finds it. Pass `change` before changing it."""
    scope = await scope_of(db, actor)
    plugin = await db.scalar(
        select(PluginConnection).where(
            PluginConnection.tenant_id == scope.tenant_id,
            PluginConnection.id == connection_id,
            *_visible(scope),
        )
    )
    if plugin is None:
        raise ApiError("not_found", "Connection not found.", 404)
    if change:
        await check_changeable(db, scope, plugin.id)
    return plugin


async def connection_out(
    db: AsyncSession, actor: Actor, connection_id: int
) -> schemas.ConnectionOut:
    rows = await _connection_rows(db, await scope_of(db, actor), connection_id)
    if not rows:
        raise ApiError("not_found", "Connection not found.", 404)
    return rows[0]


async def _sources(db: AsyncSession, plugin: PluginConnection) -> list[SourceConnection]:
    return list(
        (
            await db.scalars(
                select(SourceConnection)
                .where(SourceConnection.plugin_connection_id == plugin.id)
                .order_by(SourceConnection.id)
            )
        ).all()
    )


async def validate_crm(db: AsyncSession, scope: CrmScope, crm_id: int | None) -> int | None:
    if crm_id is None:
        if not scope.include_no_crm:
            raise ApiError(
                "invalid_crm",
                "This would go to the default CRM, which you are not in. Choose another CRM, or "
                "ask an owner or admin.",
                422,
            )
        return None
    if scope.crm_ids is not None and crm_id not in scope.crm_ids:
        # The same answer whether or not that workspace exists: they may not know of it.
        raise ApiError(
            "invalid_crm",
            "You don't work in that CRM workspace. Choose another CRM, or ask an owner or admin.",
            422,
        )
    crm = await db.scalar(
        select(CrmWorkspace).where(
            CrmWorkspace.id == crm_id, CrmWorkspace.tenant_id == scope.tenant_id
        )
    )
    if crm is None or not crm.active:
        raise ApiError("invalid_crm", "That CRM is not active in this company.", 422)
    return crm.id


def _callback(source: SourceConnection, secret: str | None) -> str | None:
    if source.preset in MARKETPLACE_PRESETS:
        from janus_api.plugins.marketplaces.service import intake_url

        return intake_url(source, secret) if secret else None
    url = _endpoint(source).ingestUrl
    if url and secret and source.kind == "webhook" and source.preset in TOKEN_IN_URL:
        return f"{url}?token={secret}"
    return url


async def connect(
    db: AsyncSession, actor: Actor, data: schemas.ConnectInput, ip: str
) -> schemas.ConnectionSecretOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    spec = registry.get(data.plugin)
    availability, note = registry.availability(spec, get_settings())
    if availability != "available":
        raise ApiError("plugin_unavailable", note or f"{spec.name} cannot be connected yet.", 422)
    if spec.page:
        raise ApiError(
            "use_own_page", f"Each person connects {spec.name} in My account → Calendar.", 422
        )
    if spec.key in alerts.KINDS:
        raise ApiError("use_alert_setup", f"Connect {spec.name} with its webhook address.", 422)
    if spec.key in payments.GATEWAYS:
        # Its payments go straight into the books.
        await lock_workspace(db, tenant_id, user_id, "billing:manage")
    elif not spec.routable:
        raise ApiError(
            "use_importer", f"{spec.name} brings data in with the importer on this page.", 422
        )
    if spec.key in MARKETPLACE_PRESETS:
        raise ApiError(
            "use_marketplace_setup",
            f"Connect {spec.name} with its own steps on this page (keys, URL or email).",
            422,
        )
    if spec.key in forms_family.PLUGINS:
        raise ApiError(
            "use_sign_in", f"Connect {spec.name} with its Sign in button on this page.", 422
        )
    if spec.key in META_PLUGINS:
        raise ApiError(
            "use_meta_login", f"Connect {spec.name} with the Connect with Facebook button.", 422
        )
    if spec.endpoint not in LEAD_ENDPOINTS:
        raise ApiError(
            "use_number_setup",
            f"Connect {spec.name} with its own steps on this page (numbers and inboxes).",
            422,
        )
    crm_id = (
        await validate_crm(db, await scope_of(db, actor), data.crmId) if spec.routable else None
    )
    origins: list[str] = []
    if spec.endpoint == "embed":
        from janus_api.sources.schemas import ConnectionCreate

        try:
            origins = ConnectionCreate(
                name=data.label, connectionKind="embed", allowedOrigins=data.origins
            ).allowedOrigins
        except ValidationError as error:
            raise ApiError(
                "invalid_origin",
                "Give your website's address like https://www.example.in (one per line).",
                422,
            ) from error
        if get_settings().environment == "production" and any(
            not o.startswith("https://") for o in origins
        ):
            raise ApiError("invalid_origin", "Website addresses must use https://.", 422)
    elif data.origins:
        raise ApiError("invalid_origin", "Website addresses only apply to website forms.", 422)
    preset = PRESETS[spec.preset]
    secret = random_token() if spec.endpoint == "webhook" else None
    source = SourceConnection(
        tenant_id=tenant_id,
        crm_id=None,
        name=data.label,
        description=spec.name,
        kind=spec.endpoint,
        preset=spec.preset,
        field_mapping=[{"rawField": r, "mapsTo": t} for r, t in preset.mapping]
        if spec.endpoint == "webhook"
        else CANONICAL_MAPPING,
        allowed_origins=origins,
        event_id_field=preset.event_id_field if spec.endpoint == "webhook" else None,
        public_key=random_token(),
        secret_encrypted=cipher().encrypt(secret.encode()).decode() if secret else None,
        owner_id=user_id,
        status="connected",
    )
    db.add(source)
    await db.flush()
    plugin = await adopt_source(
        db, source, user_id=user_id, crm_id=crm_id, label=data.label, plugin_key=spec.key
    )
    secret_kind: str | None = None
    if secret:
        secret_kind = (
            "signing_secret" if spec.preset == "custom" or spec.preset in SIGNED else "token"
        )
    if spec.preset in KEY_FROM_PROVIDER:
        # Until its key is pasted nothing verifies: the random one above is never shown.
        plugin.config = {**(plugin.config or {}), "awaiting_key": True}
        secret = secret_kind = None
    if spec.endpoint == "api_key":
        from janus_api.sources.api_keys import create_key
        from janus_api.sources.schemas import ApiKeyCreate

        made = await create_key(db, actor, source.id, ApiKeyCreate(name=data.label[:120]), ip)
        secret, secret_kind = made.key, "api_key"
    record(
        db,
        "plugin.connected",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": spec.key, "crm_id": crm_id or 0},
    )
    out = await connection_out(db, actor, plugin.id)
    return schemas.ConnectionSecretOut(
        **out.model_dump(),
        secret=secret,
        secretKind=secret_kind,
        callbackUrl=_callback(source, secret if spec.endpoint == "webhook" else None),
    )


async def save_signing_key(
    db: AsyncSession, actor: Actor, connection_id: int, data: schemas.SigningKeyInput, ip: str
) -> schemas.ConnectionOut:
    """The key Shopify or Cashfree signs with, pasted from their page; replaces the last one."""
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=True)
    source = next((s for s in await _sources(db, plugin) if s.preset in KEY_FROM_PROVIDER), None)
    if source is None:
        raise ApiError("invalid_source", "This account does not take a key.", 422)
    if source.preset in payments.GATEWAYS:
        await lock_workspace(db, tenant_id, actor.user.id, "billing:manage")
    key = data.key.get_secret_value().strip()
    if len(key) < 16 or any(ch.isspace() for ch in key):
        raise ApiError("invalid_key", "That is not a whole key: copy it again.", 422)
    source.secret_encrypted = cipher().encrypt(key.encode()).decode()
    plugin.config = {k: v for k, v in (plugin.config or {}).items() if k != "awaiting_key"}
    plugin.updated_at = now()
    record(
        db,
        "plugin.signing_key_saved",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": plugin.plugin},
    )
    await db.flush()
    return await connection_out(db, actor, plugin.id)


async def rename(
    db: AsyncSession, actor: Actor, connection_id: int, data: schemas.RenameInput
) -> schemas.ConnectionOut:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=True)
    plugin.label = data.label
    plugin.updated_at = now()
    for source in await _sources(db, plugin):
        source.name = data.label
    number = await db.scalar(
        select(WhatsAppConnection).where(
            WhatsAppConnection.tenant_id == plugin.tenant_id,
            WhatsAppConnection.plugin_connection_id == plugin.id,
        )
    )
    if number is not None:
        number.label = data.label[:80]
    if plugin.plugin in alerts.KINDS:
        (await alerts.endpoint_of(db, plugin)).description = data.label
    await db.flush()
    return await connection_out(db, actor, plugin.id)


async def disconnect(db: AsyncSession, actor: Actor, connection_id: int, ip: str) -> None:
    """Stops receiving. History, leads and chats stay; routes stay so a reconnect is one click."""
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=True)
    number = await db.scalar(
        select(WhatsAppConnection).where(
            WhatsAppConnection.tenant_id == plugin.tenant_id,
            WhatsAppConnection.plugin_connection_id == plugin.id,
        )
    )
    if number is not None:
        from janus_api.whatsapp.service import disconnect_number

        await disconnect_number(db, actor, number.connection_id, ip)
    if plugin.plugin in forms_family.PLUGINS:
        await forms_family.on_disconnect(db, plugin)
    if plugin.plugin in alerts.KINDS:
        await alerts.switch(db, plugin, False, actor.user.name)
    for source in await _sources(db, plugin):
        source.status = "disconnected"
    from janus_api.plugins.mail import forget_sign_in

    # Polling stops; a signed-in inbox's tokens are revoked (where the provider allows) and
    # forgotten.
    await forget_sign_in(db, plugin)
    plugin.status = "disconnected"
    plugin.updated_at = now()
    if plugin.plugin in META_PLUGINS:
        # Meta stops sending this Page's webhooks unless another account still needs them.
        from janus_api.plugins.meta_service import after_disconnect

        await after_disconnect(db, plugin, number)
    record(
        db,
        "plugin.disconnected",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": plugin.plugin},
    )


async def reconnect(
    db: AsyncSession, actor: Actor, connection_id: int, ip: str
) -> schemas.ConnectionOut:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=True)
    refusal = forms_family.reconnect_refusal(plugin)
    if refusal:
        raise ApiError("sign_in_again", refusal, 422)
    sources = await _sources(db, plugin)
    if plugin.plugin in META_PLUGINS:
        raise ApiError(
            "use_meta_login",
            "Connect with Facebook again (same button); Janus keeps this account's Pages, "
            "routes and history.",
            422,
        )
    if plugin.plugin in alerts.KINDS:
        await alerts.switch(db, plugin, True, actor.user.name)
    elif not sources or any(s.kind == "oauth" for s in sources):
        raise ApiError(
            "use_number_setup",
            "Connect the number or inbox again with its own steps; its chats are kept.",
            422,
        )
    for source in sources:
        source.status = "connected"
    plugin.status = "connected"
    plugin.updated_at = now()
    record(
        db,
        "plugin.reconnected",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id},
    )
    await db.flush()
    return await connection_out(db, actor, plugin.id)


async def rotate_secret(
    db: AsyncSession, actor: Actor, connection_id: int, ip: str
) -> schemas.ConnectionSecretOut:
    """A new webhook token or signing secret; the old one stops working at once."""
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=True)
    source = next(
        (
            s
            for s in await _sources(db, plugin)
            if s.kind == "webhook" and s.preset not in OWN_RECEIVER
        ),
        None,
    )
    if source is None:
        raise ApiError("invalid_source", "Only webhook connections have a token.", 422)
    if source.preset in KEY_FROM_PROVIDER:
        raise ApiError(
            "key_from_provider", "This key is made by the provider: paste the new one here.", 422
        )
    secret = random_token()
    source.secret_encrypted = cipher().encrypt(secret.encode()).decode()
    # A new token is sent the new way: in the X-Janus-Token header.
    plugin.config = {k: v for k, v in (plugin.config or {}).items() if k != "query_token"}
    record(
        db,
        "source.secret_rotated",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": source.id, "plugin_connection_id": plugin.id},
    )
    await db.flush()
    out = await connection_out(db, actor, plugin.id)
    return schemas.ConnectionSecretOut(
        **out.model_dump(),
        secret=secret,
        secretKind="signing_secret"
        if source.preset == "custom" or source.preset in SIGNED
        else "token",
        callbackUrl=_callback(source, secret),
    )


async def test(
    db: AsyncSession, actor: Actor, connection_id: int, data: schemas.TestInput, ip: str
) -> schemas.TestOut:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=data.sendTestLead)
    sources = await _sources(db, plugin)
    if plugin.plugin in alerts.KINDS:
        found = await alerts.test_checks(db, plugin)
        plugin.health_checked_at = now()
        return schemas.TestOut(ok=all(c.ok for c in found), checks=found)
    routable = plugin.plugin not in payments.GATEWAYS
    if data.sendTestLead and not routable:
        raise ApiError(
            "test_not_supported",
            "Make a small payment that names an invoice to test it; it shows in the sync log.",
            422,
        )
    routes = list(
        (
            await db.scalars(
                select(PluginRoute)
                .where(PluginRoute.connection_id == plugin.id)
                .order_by(PluginRoute.id)
            )
        ).all()
    )
    names, default = await _crm_names(db, tenant_id)
    checks: list[schemas.TestCheck] = []
    connected = plugin.status != "disconnected" and any(s.status == "connected" for s in sources)
    checks.append(
        schemas.TestCheck(
            name="Connected",
            ok=connected,
            detail="Receiving" if connected else "Disconnected: reconnect it first.",
        )
    )
    number = await db.scalar(
        select(WhatsAppConnection).where(
            WhatsAppConnection.tenant_id == plugin.tenant_id,
            WhatsAppConnection.plugin_connection_id == plugin.id,
        )
    )
    if number is not None:
        from janus_api.whatsapp.service import check_health

        try:
            health = await check_health(db, actor, number.connection_id)
            checks.append(
                schemas.TestCheck(
                    name="Provider",
                    ok=True,
                    detail=f"{health.providerLabel} answered"
                    + (f"; quality {health.qualityRating}" if health.qualityRating else ""),
                )
            )
        except ApiError as error:
            checks.append(schemas.TestCheck(name="Provider", ok=False, detail=error.message))
        checks.append(
            schemas.TestCheck(
                name="Webhook",
                ok=number.webhook_verified_at is not None,
                detail="Checked by the provider"
                if number.webhook_verified_at
                else "Not checked yet: finish the webhook step.",
            )
        )
    if plugin.plugin in forms_family.PLUGINS:
        checks.extend(await forms_family.test_checks(db, plugin))
    for source in sources:
        if source.kind == "webhook" and source.preset not in OWN_RECEIVER:
            from janus_api.sources.service import webhook_secret

            try:
                webhook_secret(source)
                checks.append(schemas.TestCheck(name="Token", ok=True, detail="Stored safely"))
            except ApiError:
                checks.append(
                    schemas.TestCheck(
                        name="Token",
                        ok=False,
                        detail="Cannot be read with this server's keys: make a new token.",
                    )
                )
    enabled = [r for r in routes if r.enabled]
    mine = await _routes_in(db, await scope_of(db, actor), [plugin.id])
    for route in (r for r in routes if r.id in mine):
        crm_ok = route.crm_id is None or route.crm_id in names
        checks.append(
            schemas.TestCheck(
                name=f"CRM: {_crm_label(route.crm_id, names, default)}",
                ok=crm_ok,
                detail=("Switched on" if route.enabled else "Switched off")
                if crm_ok
                else "This CRM no longer exists: choose another in Lead Sources.",
            )
        )
    if sources and sources[0].preset in KEY_FROM_PROVIDER:
        waiting = bool((plugin.config or {}).get("awaiting_key"))
        checks.append(
            schemas.TestCheck(
                name="Key",
                ok=not waiting,
                detail="Not pasted yet: nothing is accepted until it is." if waiting else "Saved",
            )
        )
    if routable and number is None and not enabled:
        checks.append(
            schemas.TestCheck(
                name="Switched on",
                ok=False,
                detail="Not switched on in any CRM: turn it on in CRM & Sales → Lead Sources.",
            )
        )
    event_id: str | None = None
    if data.sendTestLead:
        if number is not None:
            raise ApiError(
                "test_not_supported",
                "Send a message to the number (or an email to the inbox) to test it.",
                422,
            )
        receiver = next((s for s in sources if s.status == "connected"), None)
        if receiver is None or not enabled:
            raise ApiError(
                "not_ready",
                "Reconnect it and switch it on in a CRM before sending a test lead.",
                409,
            )
        from janus_api.sources.ingest import store_event

        token = random_token()[:12]
        payload: dict[str, object] = {
            "name": "Test lead from Janus",
            "email": f"test-lead-{token.lower().replace('_', '-')}@example.com",
            "requirement": f"A test sent from Plugins by {actor.user.name or 'an admin'}. "
            "You can mark it lost.",
        }
        receipt = await store_event(
            db, receiver, payload, str(payload).encode(), f"janus-test:{token}", test=True
        )
        event_id = receipt.id
        record(
            db,
            "plugin.test_lead_sent",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            ip=ip,
            details={"connection_id": plugin.id, "receipt_id": int(receipt.id)},
        )
    plugin.health_checked_at = now()
    return schemas.TestOut(ok=all(c.ok for c in checks), checks=checks, testEventId=event_id)


async def events(
    db: AsyncSession, actor: Actor, connection_id: int, before_id: int | None, limit: int
) -> list[schemas.SyncEventOut]:
    """The sync log, newest first."""
    tenant_id = actor.session.tenant_id
    scope = await scope_of(db, actor)
    plugin = await get_plugin(db, actor, connection_id)
    source_ids = [s.id for s in await _sources(db, plugin)]
    if not source_ids:
        return []
    names, default = await _crm_names(db, tenant_id)
    query = (
        select(IngestReceipt, RawEvent, Lead.crm_id)
        .join(
            RawEvent,
            and_(
                RawEvent.receipt_id == IngestReceipt.id,
                RawEvent.received_day == IngestReceipt.received_day,
            ),
        )
        .outerjoin(Lead, and_(Lead.id == RawEvent.lead_id, Lead.tenant_id == tenant_id))
        .where(
            IngestReceipt.tenant_id == tenant_id,
            IngestReceipt.connection_id.in_(source_ids),
            *events_in(scope),
        )
        .order_by(IngestReceipt.id.desc())
        .limit(limit)
    )
    if before_id is not None:
        query = query.where(IngestReceipt.id < before_id)
    rows = (await db.execute(query)).all()
    out = []
    for receipt, event, lead_crm in rows:
        crm_id = lead_crm or event.crm_id
        out.append(
            schemas.SyncEventOut(
                id=str(receipt.id),
                receivedAt=event.received_at,
                status=event.status,
                result=event.result,
                summary=" · ".join(
                    part
                    for part in (
                        words.summary(event.status, event.result, event.error_code),
                        payments.detail(event),
                    )
                    if part
                ),
                reason=words.reason(event.error_code),
                leadId=str(event.lead_id) if event.lead_id else None,
                customerId=str(event.contact_id) if event.contact_id else None,
                crmId=str(crm_id) if crm_id else None,
                crmName=_crm_label(crm_id, names, default)
                if crm_id or event.owner_rule is not None
                else None,
                retryable=event.status == "failed"
                or event.result in {"not_routed", "payment_unmatched"},
            )
        )
    return out


async def retry(
    db: AsyncSession, actor: Actor, connection_id: int, event_id: int
) -> schemas.SyncEventOut:
    """A failed event goes again to the CRM it arrived for; one that arrived while nothing was
    switched on goes to the first CRM switched on now."""
    from janus_api.plugins.routing import arrival_routes, snapshot
    from janus_api.sources.service import retry_failed_event
    from janus_api.worker.service import enqueue

    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    scope = await scope_of(db, actor)
    plugin = await get_plugin(db, actor, connection_id)
    sources = {s.id: s for s in await _sources(db, plugin)}
    receipt = await db.get(IngestReceipt, event_id)
    if receipt is None or receipt.connection_id not in sources:
        raise ApiError("not_found", "Event not found.", 404)
    event = await db.scalar(
        select(RawEvent)
        .outerjoin(Lead, and_(Lead.id == RawEvent.lead_id, Lead.tenant_id == tenant_id))
        .where(
            RawEvent.receipt_id == receipt.id,
            RawEvent.received_day == receipt.received_day,
            *events_in(scope),
        )
    )
    if event is None:
        raise ApiError("not_found", "Event not found.", 404)
    if event.preset in payments.GATEWAYS:
        await lock_workspace(db, tenant_id, actor.user.id, "billing:manage")
        if event.status != "failed" and event.result != "payment_unmatched":
            raise ApiError("invalid_state", "This payment is already recorded.", 422)
        await payments.settle(db, event, actor.user.id)
        record(
            db,
            "source.event_retried",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            details={"connection_id": receipt.connection_id, "receipt_id": receipt.id},
        )
    elif event.result == "not_routed":
        source = sources[receipt.connection_id]
        _, routes = await arrival_routes(db, source, event.payload)
        mine = await _routes_in(db, scope, [plugin.id])
        routes = [r for r in routes if r.id in mine]
        if not routes:
            raise ApiError(
                "not_switched_on",
                "It is still not switched on in any CRM: turn it on in Lead Sources first.",
                409,
            )
        for key, value in snapshot(routes[0], source).items():
            setattr(event, key, value)
        event.status, event.result, event.processed_at = "pending", None, None
        await enqueue(db, tenant_id, receipt.id)
        record(
            db,
            "source.event_retried",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            details={"connection_id": receipt.connection_id, "receipt_id": receipt.id},
        )
        await db.flush()
    else:
        await retry_failed_event(db, scope, actor.user.id, receipt.connection_id, receipt.id)
    rows = await events(db, actor, connection_id, receipt.id + 1, 1)
    return rows[0]


# ── Routes (each workspace's switches) ───────────────────────────────────────────────────────


def _route_out(
    route: PluginRoute,
    plugin: PluginConnection,
    health: str,
    names: dict[int, str],
    default: str,
    endpoint_mapping: list[dict[str, str]],
    leads: int,
) -> schemas.RouteOut:
    spec = registry.PLUGINS.get(plugin.plugin)
    rules = dict(route.owner_rules or {})
    return schemas.RouteOut(
        id=str(route.id),
        connectionId=str(plugin.id),
        plugin=plugin.plugin,
        pluginName=spec.name if spec else plugin.plugin,
        connectionLabel=plugin.label,
        connectionHealth=health,
        workspace=route.workspace,
        crmId=str(route.crm_id) if route.crm_id else None,
        crmName=_crm_label(route.crm_id, names, default),
        enabled=route.enabled,
        stage=route.stage,
        ownerRule=route.owner_rule,
        ownerRules=schemas.OwnerRules(
            userId=rules.get("userId"),
            members=list(rules.get("members") or []),
            field=rules.get("field"),
            rules=[schemas.OwnerRuleItem(**r) for r in rules.get("rules") or []],
        ),
        sourceLabel=route.source_label,
        fieldMapping=route.field_mapping,
        endpointMapping=endpoint_mapping,
        filter=route.filter,
        repeatMode=route.repeat_mode,
        singleRoute=bool(spec and spec.single_route),
        leads=leads,
        lastEventAt=plugin.last_event_at,
    )


async def list_routes(
    db: AsyncSession, actor: Actor, workspace: str = "crm_sales", crm_id: int | None = None
) -> list[schemas.RouteOut]:
    tenant_id = actor.session.tenant_id
    scope = await scope_of(db, actor, crm_id)
    connections = {int(c.id): c for c in await _connection_rows(db, scope)}
    query = select(PluginRoute).where(
        PluginRoute.tenant_id == tenant_id,
        PluginRoute.workspace == workspace,
        *scope.workspace(PluginRoute.crm_id),
    )
    if crm_id is not None:
        query = query.where(PluginRoute.crm_id == crm_id)
    routes = list((await db.scalars(query.order_by(PluginRoute.id))).all())
    plugins = {
        p.id: p
        for p in (
            await db.scalars(
                select(PluginConnection).where(PluginConnection.tenant_id == tenant_id)
            )
        ).all()
    }
    mappings = {
        s.plugin_connection_id: list(s.field_mapping)
        for s in (
            await db.scalars(
                select(SourceConnection)
                .where(
                    SourceConnection.tenant_id == tenant_id,
                    SourceConnection.plugin_connection_id.is_not(None),
                )
                .order_by(SourceConnection.id.desc())
            )
        ).all()
    }
    leads: dict[int | None, int] = dict(
        (
            await db.execute(
                select(RawEvent.route_id, func.count(func.distinct(RawEvent.lead_id)))
                .where(
                    RawEvent.tenant_id == tenant_id,
                    RawEvent.route_id.in_([r.id for r in routes] or [0]),
                    RawEvent.result.in_(("new_profile", "merged")),
                )
                .group_by(RawEvent.route_id)
            )
        )
        .tuples()
        .all()
    )
    names, default = await _crm_names(db, tenant_id)
    out = []
    for route in routes:
        plugin = plugins.get(route.connection_id)
        if plugin is None:
            continue
        health = connections[plugin.id].health if plugin.id in connections else "disconnected"
        out.append(
            _route_out(
                route,
                plugin,
                health,
                names,
                default,
                mappings.get(plugin.id, []),
                int(leads.get(route.id, 0)),
            )
        )
    return out


async def route_summaries(db: AsyncSession, actor: Actor) -> list[schemas.RouteSummaryOut]:
    """The routes switched on in the CRMs this person may use, for anyone who works leads."""
    tenant_id = actor.session.tenant_id

    def shown(route: schemas.RouteOut) -> bool:
        # Importers and sources outside CRM & Sales are not switched on per CRM: not listed.
        spec = registry.PLUGINS.get(route.plugin)
        return spec is not None and spec.routable and "crm_sales" in spec.workspaces

    routes = [r for r in await list_routes(db, actor) if r.enabled and shown(r)]
    if not routes:
        return []
    connections = {c.id: c for c in await _connection_rows(db, await scope_of(db, actor))}
    wanted: set[int] = set()
    for r in routes:
        rules = r.ownerRules
        wanted.update(rules.members)
        wanted.update(item.userId for item in rules.rules)
        if rules.userId:
            wanted.add(rules.userId)
    names: dict[int, str] = {}
    if wanted:
        rows = await db.execute(
            select(User.id, User.name, User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(
                Membership.tenant_id == tenant_id,
                Membership.status == "active",
                User.id.in_(wanted),
            )
        )
        names = {user_id: name or email for user_id, name, email in rows.all()}

    def name_of(user_id: int | None) -> str | None:
        return names.get(user_id) if user_id else None

    out = []
    for r in routes:
        connection = connections.get(r.connectionId)
        rules = r.ownerRules
        if r.ownerRule == "fixed":
            owners = [n for n in [name_of(rules.userId)] if n]
        elif r.ownerRule == "round_robin":
            owners = [n for n in (name_of(m) for m in rules.members) if n]
        elif r.ownerRule == "by_field":
            owners = list(dict.fromkeys(n for n in (name_of(i.userId) for i in rules.rules) if n))
        else:
            owners = []
        out.append(
            schemas.RouteSummaryOut(
                id=r.id,
                connectionId=r.connectionId,
                plugin=r.plugin,
                pluginName=r.pluginName,
                category=connection.category if connection else "",
                connectionLabel=r.connectionLabel,
                connectionHealth=r.connectionHealth,
                healthReason=connection.healthReason if connection else "",
                crmId=r.crmId,
                crmName=r.crmName,
                stage=r.stage,
                ownerRule=r.ownerRule,
                ownerNames=owners,
                ownerField=rules.field if r.ownerRule == "by_field" else None,
                fallbackName=None if r.ownerRule == "fixed" else name_of(rules.userId),
                singleRoute=r.singleRoute,
                leads=r.leads,
                received7d=connection.received7d if connection else 0,
                lastEventAt=r.lastEventAt,
            )
        )
    return out


async def _route(db: AsyncSession, actor: Actor, route_id: int) -> PluginRoute:
    scope = await scope_of(db, actor)
    route = await db.scalar(
        select(PluginRoute).where(
            PluginRoute.tenant_id == scope.tenant_id,
            PluginRoute.id == route_id,
            *scope.workspace(PluginRoute.crm_id),
        )
    )
    if route is None:
        raise ApiError("not_found", "That lead source setting was not found.", 404)
    return route


async def _check_people(db: AsyncSession, tenant_id: int, rules: schemas.OwnerRules) -> None:
    people = {rules.userId} if rules.userId else set()
    people |= set(rules.members) | {r.userId for r in rules.rules}
    for person in people:
        if not await active_member(db, tenant_id, int(person)):
            raise ApiError("not_in_company", "Choose people who are active in this company.", 422)


async def _route_permission(db: AsyncSession, actor: Actor) -> None:
    # Switching a source on for a CRM is sources:manage today (owners and admins). A CRM admin
    # role may later be given this for its own CRM only; this is the one place to widen it.
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")


async def _after_route_change(
    db: AsyncSession, plugin: PluginConnection, route: PluginRoute
) -> None:
    """A chat number's CRM lives on its route; the number's own copy follows."""
    number = await db.scalar(
        select(WhatsAppConnection).where(
            WhatsAppConnection.tenant_id == plugin.tenant_id,
            WhatsAppConnection.plugin_connection_id == plugin.id,
        )
    )
    if number is not None:
        first = await _first_route(db, plugin.id)
        if first is not None and first.id == route.id:
            number.crm_id = route.crm_id


def _owner_rules_json(rules: schemas.OwnerRules) -> dict[str, object]:
    data: dict[str, object] = {}
    if rules.userId:
        data["userId"] = rules.userId
    if rules.members:
        data["members"] = list(dict.fromkeys(rules.members))
    if rules.field:
        data["field"] = rules.field
    if rules.rules:
        data["rules"] = [r.model_dump() for r in rules.rules]
    return data


async def _out_one(db: AsyncSession, actor: Actor, route_id: int) -> schemas.RouteOut:
    for row in await list_routes(db, actor):
        if row.id == str(route_id):
            return row
    raise ApiError("not_found", "That lead source setting was not found.", 404)


async def create_route(
    db: AsyncSession, actor: Actor, data: schemas.RouteCreate
) -> schemas.RouteOut:
    tenant_id = actor.session.tenant_id
    await _route_permission(db, actor)
    plugin = await get_plugin(db, actor, data.connectionId)
    spec = registry.PLUGINS.get(plugin.plugin)
    if spec is None or data.workspace not in spec.workspaces:
        raise ApiError("not_for_workspace", "This plugin cannot be switched on here.", 422)
    if spec.single_route:
        raise ApiError(
            "single_route",
            f"A {spec.name} account files its chats in one CRM: change which one in its "
            "settings instead.",
            422,
        )
    if data.enabled and plugin.status == "disconnected":
        raise ApiError(
            "not_connected",
            f"{plugin.label} is disconnected. An owner or admin reconnects it in Business "
            "Management → Plugins.",
            409,
        )
    crm_id = await validate_crm(db, await scope_of(db, actor), data.crmId)
    await _check_people(db, tenant_id, data.ownerRules)
    route = PluginRoute(
        tenant_id=tenant_id,
        connection_id=plugin.id,
        workspace=data.workspace,
        crm_id=crm_id,
        enabled=data.enabled,
        stage=data.stage,
        owner_rule=data.ownerRule,
        owner_rules=_owner_rules_json(data.ownerRules),
        source_label=data.sourceLabel.strip(),
        field_mapping=[m.model_dump() for m in data.fieldMapping] if data.fieldMapping else None,
        filter=[f.model_dump() for f in data.filter],
        repeat_mode=data.repeatMode or spec.repeat_default,
        created_by=actor.user.id,
    )
    db.add(route)
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError as error:
        raise ApiError(
            "already_on", "It is already set up for that CRM: change that one instead.", 409
        ) from error
    record(
        db,
        "plugin.route_created",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"route_id": route.id, "connection_id": plugin.id, "crm_id": crm_id or 0},
    )
    return await _out_one(db, actor, route.id)


async def update_route(
    db: AsyncSession, actor: Actor, route_id: int, data: schemas.RouteUpdate
) -> schemas.RouteOut:
    tenant_id = actor.session.tenant_id
    await _route_permission(db, actor)
    route = await _route(db, actor, route_id)
    plugin = await get_plugin(db, actor, route.connection_id)
    spec = registry.PLUGINS.get(plugin.plugin)
    single = bool(spec and spec.single_route)
    changes: dict[str, DetailValue] = {}
    fields = data.model_fields_set
    if "crmId" in fields:
        crm_id = await validate_crm(db, await scope_of(db, actor), data.crmId)
        if crm_id != route.crm_id:
            changes["crm"] = [route.crm_id or 0, crm_id or 0]
        route.crm_id = crm_id
    if data.enabled is not None:
        if single and not data.enabled:
            raise ApiError(
                "single_route",
                "Chats on this number are always filed in a CRM. Disconnect the number in "
                "Business Management → Plugins to stop it.",
                422,
            )
        if data.enabled and plugin.status == "disconnected":
            raise ApiError(
                "not_connected",
                f"{plugin.label} is disconnected. An owner or admin reconnects it in Business "
                "Management → Plugins.",
                409,
            )
        if data.enabled != route.enabled:
            changes["enabled"] = data.enabled
        route.enabled = data.enabled
    if single and fields - {"crmId", "enabled", "sourceLabel"}:
        raise ApiError(
            "single_route",
            "Who answers this number's chats is set in Chats → Routing.",
            422,
        )
    rule = data.ownerRule or route.owner_rule
    rules = data.ownerRules
    if data.ownerRule is not None or rules is not None:
        current = schemas.OwnerRules.model_validate(route.owner_rules or {})
        try:
            candidate = schemas.RouteInput(ownerRule=rule, ownerRules=rules or current)
        except ValidationError as error:
            message = error.errors()[0].get("msg", "").removeprefix("Value error, ")
            raise ApiError(
                "invalid_owner_rule", message or "Complete the owner rule.", 422
            ) from error
        await _check_people(db, tenant_id, candidate.ownerRules)
        route.owner_rule = rule
        route.owner_rules = _owner_rules_json(candidate.ownerRules)
        changes["owner_rule"] = rule
    if "stage" in fields or "stage" in data.clear:
        route.stage = None if "stage" in data.clear else data.stage
    if data.sourceLabel is not None:
        route.source_label = data.sourceLabel.strip()
    if data.fieldMapping is not None or "fieldMapping" in data.clear:
        route.field_mapping = (
            None
            if "fieldMapping" in data.clear
            else [m.model_dump() for m in data.fieldMapping or []]
        )
    if data.filter is not None:
        route.filter = [f.model_dump() for f in data.filter]
    if data.repeatMode is not None:
        route.repeat_mode = data.repeatMode
    route.updated_at = now()
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError as error:
        raise ApiError(
            "already_on", "It is already set up for that CRM: change that one instead.", 409
        ) from error
    await _after_route_change(db, plugin, route)
    record(
        db,
        "plugin.route_updated",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"route_id": route.id, "connection_id": plugin.id, **changes},
    )
    await db.flush()
    return await _out_one(db, actor, route.id)


async def delete_route(db: AsyncSession, actor: Actor, route_id: int) -> None:
    tenant_id = actor.session.tenant_id
    await _route_permission(db, actor)
    route = await _route(db, actor, route_id)
    plugin = await get_plugin(db, actor, route.connection_id)
    spec = registry.PLUGINS.get(plugin.plugin)
    if spec and spec.single_route:
        raise ApiError("single_route", "A chat number always files its chats in one CRM.", 422)
    await db.delete(route)
    record(
        db,
        "plugin.route_deleted",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        details={"route_id": route_id, "connection_id": plugin.id},
    )
