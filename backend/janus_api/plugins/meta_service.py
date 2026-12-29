"""Connect Meta from Plugins: Lead Ads (Pages and forms), Messenger and Instagram Direct.

The admin clicks Connect, signs in with Facebook Login for Business (the configuration names the
permissions and lets them pick the businesses, Pages and Instagram accounts to share), and comes
back to Janus. Janus then:

  Lead Ads   keeps the sign-in (a system-user token never expires; a person's token is swapped
             for the long-lived one, about 60 days, and Plugins warns before it runs out), lists
             the Pages, and once the admin picks Pages (and optionally forms) subscribes the app
             to each Page's `leadgen` webhook and brings in the last 90 days.
  Messenger  makes one chat channel per Page (one per Instagram account for Instagram) and
  Instagram  subscribes the Page to message webhooks; chats arrive in Chats like WhatsApp.

Managing all of it needs sources:manage with a verified email, as every plugin.
"""

import json
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, digest, now, random_token
from janus_api.org.service import lock_workspace
from janus_api.plugins import meta_schemas as ms
from janus_api.plugins.models import MetaPage, PluginConnection
from janus_api.plugins.providers import meta_chat, meta_graph, meta_leads
from janus_api.plugins.providers.meta_graph import MetaError
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp.models import WhatsAppConnection

LEAD_FIELDS = ["leadgen"]
CHAT_FIELDS = [
    "messages",
    "messaging_postbacks",
    "message_echoes",
    "message_deliveries",
    "message_reads",
]
# What the Facebook Login for Business configurations must ask for (App Review: Advanced Access
# for each; https://developers.facebook.com/docs/permissions/).
PERMISSIONS = {
    "leads": [
        "leads_retrieval",
        "pages_manage_metadata",
        "pages_show_list",
        "pages_read_engagement",
        "pages_manage_ads",
        "ads_management",
        "business_management",
    ],
    "messenger": [
        "pages_messaging",
        "pages_manage_metadata",
        "pages_show_list",
        "pages_read_engagement",
        "business_management",
    ],
    "instagram": [
        "instagram_basic",
        "instagram_manage_messages",
        "pages_manage_metadata",
        "pages_show_list",
        "pages_read_engagement",
        "business_management",
    ],
}
APPROVAL = "Janus is being approved by Meta for this. Until then, connect through your provider."


def config_id(purpose: str) -> str:
    s = get_settings()
    if purpose == "leads":
        return s.meta_login_config_id
    return s.meta_messaging_config_id or s.meta_login_config_id


def available(purpose: str) -> bool:
    from janus_api.plugins.catalog import meta_leads_app, meta_messaging_app

    check = meta_leads_app if purpose == "leads" else meta_messaging_app
    return check(get_settings()) is None


def status() -> ms.MetaStatus:
    s = get_settings()
    return ms.MetaStatus(
        leads=available("leads"),
        messaging=available("messenger"),
        whatsapp=bool(meta_graph.configured() and s.meta_es_config_id),
        reason="" if available("leads") else APPROVAL,
        graphVersion=s.meta_graph_version,
        redirectUri=meta_graph.redirect_uri(),
        humanAgent=s.meta_human_agent,
        permissions=PERMISSIONS,
    )


def _encrypt(value: str) -> str:
    return cipher().encrypt(value.encode()).decode()


async def login(db: AsyncSession, actor: Actor, data: ms.LoginInput) -> ms.LoginOut:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    if not available(data.purpose):
        raise ApiError("plugin_unavailable", APPROVAL, 422)
    state = meta_graph.sign_state(tenant_id, actor.user.id, data.purpose)
    return ms.LoginOut(url=meta_graph.login_url(config_id(data.purpose), state))


async def _sign_in(code: str) -> tuple[str, dict[str, Any]]:
    """The code → a token that lasts: a system-user token as it is (it does not expire), a
    person's token swapped for the long-lived one."""
    token = await meta_graph.exchange_code(code)
    info = await meta_graph.debug(token)
    if info.get("is_valid") is False:
        raise MetaError("token", detail="not valid")
    if str(info.get("type", "")).upper() == "USER":
        token, _ = await meta_graph.long_lived(token)
        info = await meta_graph.debug(token)
    return token, info


async def finish(db: AsyncSession, actor: Actor, data: ms.FinishInput, ip: str) -> ms.FinishOut:
    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    await lock_workspace(db, tenant_id, user_id, "sources:manage")
    purpose = meta_graph.check_state(data.state, tenant_id, user_id)
    if not available(purpose):
        raise ApiError("plugin_unavailable", APPROVAL, 422)
    token, info = await _sign_in(data.code)
    pages = await meta_leads.list_pages(token)
    if purpose == "leads":
        plugin = await _lead_connection(db, actor, token, info, ip)
        await _store_pages(db, plugin, pages)
        await db.flush()
        return ms.FinishOut(
            purpose="leads", connectionId=str(plugin.id), pages=await pages_out(db, plugin)
        )
    channels = []
    for page in pages:
        channels.extend(await _chat_channels(db, actor, purpose, page, info))
    record(
        db,
        f"plugin.meta_{purpose}_connected",
        user_id=user_id,
        tenant_id=tenant_id,
        ip=ip,
        details={"channels": sum(1 for c in channels if c.ok)},
    )
    if not channels:
        what = "Page" if purpose == "messenger" else "Instagram professional account"
        channels.append(
            ms.ChannelOut(
                connectionId=None,
                channel=purpose,
                name="",
                ok=False,
                detail=f"No {what} was shared with Janus. Connect again and pick at least one "
                "in the Facebook window"
                + (
                    "; an Instagram account must be a professional account linked to a Page."
                    if purpose == "instagram"
                    else "."
                ),
            )
        )
    return ms.FinishOut(purpose=purpose, channels=channels)


async def _lead_connection(
    db: AsyncSession, actor: Actor, token: str, info: dict[str, Any], ip: str
) -> PluginConnection:
    """One Meta Lead Ads account per Facebook sign-in (person or business system user); signing
    in again as the same one renews it instead of adding another."""
    from janus_api.plugins.service import (
        adopt_source,
        check_changeable,
        scope_of,
        validate_crm,
    )
    from janus_api.sources.presets import PRESETS

    tenant_id = actor.session.tenant_id
    meta_user = str(info.get("user_id") or "")[:40]
    expires = info.get("expires_at")
    expires_at = None
    if isinstance(expires, int) and expires > 0:
        from datetime import UTC, datetime

        expires_at = datetime.fromtimestamp(expires, UTC)
    existing = None
    if meta_user:
        existing = await db.scalar(
            select(PluginConnection).where(
                PluginConnection.tenant_id == tenant_id,
                PluginConnection.plugin == "meta_lead_ads",
                PluginConnection.config["meta_user_id"].astext == meta_user,
            )
        )
    scope = await scope_of(db, actor)
    if existing is not None:
        await check_changeable(db, scope, existing.id)
    else:
        await validate_crm(db, scope, None)
    try:
        me = await meta_graph.call("GET", "me", token, params={"fields": "id,name"})
        who = str(me.get("name") or "")[:80]
    except MetaError:
        who = ""
    config: dict[str, object] = {
        "meta_user_id": meta_user,
        "token_type": str(info.get("type") or "")[:20],
        "scopes": [str(s)[:60] for s in (info.get("scopes") or [])][:40],
    }
    if existing is not None:
        existing.credentials_encrypted = _encrypt(token)
        existing.token_expires_at = expires_at
        existing.status = "connected"
        existing.last_error = None
        existing.config = {**(existing.config or {}), **config}
        existing.updated_at = now()
        for source in (
            await db.scalars(
                select(SourceConnection).where(SourceConnection.plugin_connection_id == existing.id)
            )
        ).all():
            source.status = "connected"
        record(
            db,
            "plugin.reconnected",
            user_id=actor.user.id,
            tenant_id=tenant_id,
            ip=ip,
            details={"connection_id": existing.id, "plugin": "meta_lead_ads"},
        )
        return existing
    label = f"Facebook – {who}" if who else "Meta Lead Ads"
    preset = PRESETS["meta_lead_ads"]
    source = SourceConnection(
        tenant_id=tenant_id,
        crm_id=None,
        name=label,
        description="Meta Lead Ads (Facebook and Instagram Instant Forms)",
        kind="webhook",
        preset="meta_lead_ads",
        field_mapping=[{"rawField": r, "mapsTo": t} for r, t in preset.mapping],
        allowed_origins=[],
        event_id_field=preset.event_id_field,
        public_key=random_token(),
        secret_encrypted=None,
        owner_id=actor.user.id,
        status="connected",
    )
    db.add(source)
    await db.flush()
    plugin = await adopt_source(
        db, source, user_id=actor.user.id, crm_id=None, label=label, plugin_key="meta_lead_ads"
    )
    plugin.credentials_encrypted = _encrypt(token)
    plugin.token_expires_at = expires_at
    plugin.config = config
    record(
        db,
        "plugin.connected",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": "meta_lead_ads"},
    )
    return plugin


def _tasks(page: dict[str, Any]) -> list[str]:
    tasks = page.get("tasks")
    return (
        [str(t)[:30] for t in tasks if isinstance(t, str)][:20] if isinstance(tasks, list) else []
    )


async def _store_pages(
    db: AsyncSession, plugin: PluginConnection, pages: list[dict[str, Any]]
) -> None:
    rows = {
        p.page_id: p
        for p in (
            await db.scalars(select(MetaPage).where(MetaPage.plugin_connection_id == plugin.id))
        ).all()
    }
    seen = set()
    for page in pages:
        page_id = str(page.get("id") or "")
        token = page.get("access_token")
        if not page_id.isdigit() or len(page_id) > 40 or not isinstance(token, str) or not token:
            continue
        seen.add(page_id)
        ig = page.get("instagram_business_account")
        row = rows.get(page_id)
        if row is None:
            row = MetaPage(
                tenant_id=plugin.tenant_id,
                plugin_connection_id=plugin.id,
                page_id=page_id,
                leads=False,
                form_ids=[],
                forms=[],
                backfill={},
            )
            db.add(row)
        row.name = str(page.get("name") or "")[:200]
        row.page_token_encrypted = _encrypt(token)
        row.tasks = _tasks(page)
        row.ig_account_id = (
            str(ig.get("id"))[:40] if isinstance(ig, dict) and ig.get("id") else None
        )
        row.ig_username = (
            str(ig.get("username"))[:100] if isinstance(ig, dict) and ig.get("username") else None
        )
        if row.status != "active":
            row.status, row.last_error = "active", None
        row.updated_at = now()
    for page_id, row in rows.items():
        if page_id not in seen and row.status != "removed":
            row.status = "removed"
            row.last_error = "No longer shared with Janus in Facebook: connect again and pick it."
            row.updated_at = now()
    await db.flush()


def _can_leads(row: MetaPage) -> bool:
    return "ADVERTISE" in (row.tasks or []) or "MANAGE" in (row.tasks or [])


def _can_message(row: MetaPage) -> bool:
    return bool({"MODERATE", "MESSAGING", "MANAGE"} & set(row.tasks or []))


def page_out(row: MetaPage) -> ms.PageOut:
    states = row.backfill or {}
    return ms.PageOut(
        pageId=row.page_id,
        name=row.name,
        canLeads=_can_leads(row),
        canMessage=_can_message(row),
        instagram=f"@{row.ig_username}" if row.ig_username else None,
        leads=row.leads,
        formIds=[str(f) for f in row.form_ids or []],
        forms=[
            ms.FormOut(
                id=str(f.get("id")),
                name=str(f.get("name") or ""),
                status=str(f.get("status") or ""),
            )
            for f in row.forms or []
            if isinstance(f, dict)
        ],
        status=row.status,
        lastError=row.last_error,
        backfilled=sum(
            s["count"]
            for s in states.values()
            if isinstance(s, dict) and isinstance(s.get("count"), int)
        ),
        backfillDone=all(bool(s.get("done")) for s in states.values() if isinstance(s, dict)),
    )


async def _connection(
    db: AsyncSession, actor: Actor, connection_id: int, *, change: bool = False
) -> PluginConnection:
    from janus_api.plugins.service import get_plugin

    plugin = await get_plugin(db, actor, connection_id, change=change)
    if plugin.plugin != "meta_lead_ads":
        raise ApiError("not_found", "Meta connection not found.", 404)
    return plugin


async def pages_out(db: AsyncSession, plugin: PluginConnection) -> list[ms.PageOut]:
    rows = (
        await db.scalars(
            select(MetaPage)
            .where(MetaPage.plugin_connection_id == plugin.id)
            .order_by(MetaPage.status, MetaPage.name)
        )
    ).all()
    return [page_out(r) for r in rows]


async def list_pages(
    db: AsyncSession, actor: Actor, connection_id: int, refresh: bool
) -> list[ms.PageOut]:
    tenant_id = actor.session.tenant_id
    plugin = await _connection(db, actor, connection_id, change=refresh)
    if refresh:
        await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
        if not plugin.credentials_encrypted:
            raise ApiError("use_meta_login", "Connect with Facebook again.", 422)
        try:
            pages = await meta_leads.list_pages(meta_leads.decrypt(plugin.credentials_encrypted))
        except MetaError as error:
            await _attention(db, plugin, error)
            raise
        await _store_pages(db, plugin, pages)
        for row in (
            await db.scalars(
                select(MetaPage).where(
                    MetaPage.plugin_connection_id == plugin.id, MetaPage.status != "removed"
                )
            )
        ).all():
            if _can_leads(row):
                await _refresh_forms(row)
    return await pages_out(db, plugin)


async def _refresh_forms(row: MetaPage) -> None:
    try:
        row.forms = await meta_leads.list_forms(
            meta_leads.decrypt(row.page_token_encrypted), row.page_id
        )
    except MetaError as error:
        if error.kind in ("token", "permission"):
            row.status = "needs_attention"
            row.last_error = (
                "Janus cannot see this Page's forms: the person who connected needs the "
                "Advertise task on the Page, and Janus needs lead access."
            )


async def _attention(db: AsyncSession, plugin: PluginConnection, error: MetaError) -> None:
    if error.kind in ("token", "permission"):
        plugin.status = "needs_attention"
        plugin.last_error = error.message[:300]
        plugin.last_error_at = now()


async def save_pages(
    db: AsyncSession, actor: Actor, connection_id: int, data: ms.PagesInput, ip: str
) -> ms.PagesOut:
    """The Pages (and forms) whose leads come to Janus. Switching a Page on subscribes the app
    to its leadgen webhook and brings in the last 90 days; switching it off unsubscribes (unless
    another account still needs the Page)."""
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await _connection(db, actor, connection_id, change=True)
    if plugin.status == "disconnected":
        raise ApiError("use_meta_login", "Connect with Facebook again first.", 422)
    rows = {
        r.page_id: r
        for r in (
            await db.scalars(select(MetaPage).where(MetaPage.plugin_connection_id == plugin.id))
        ).all()
    }
    problems: list[str] = []
    for choice in data.pages:
        row = rows.get(choice.pageId)
        if row is None or row.status == "removed":
            raise ApiError("not_found", "That Page is not shared with Janus.", 404)
        if choice.leads and not _can_leads(row):
            raise ApiError(
                "meta_page_role",
                f"To bring in leads from {row.name}, the person who connects needs the "
                "Advertise task on that Page (Meta Business Suite → Settings → Page access).",
                422,
            )
        if choice.leads and not row.forms:
            await _refresh_forms(row)
        known = {str(f.get("id")) for f in row.forms or [] if isinstance(f, dict)}
        picked = sorted({f for f in choice.formIds if f in known})
        if len(picked) != len(set(choice.formIds)):
            raise ApiError("invalid_form", "Pick forms from the list for this Page.", 422)
        changed = row.leads != choice.leads
        row.leads, row.form_ids = choice.leads, picked
        row.updated_at = now()
        await db.flush()
        if changed or (choice.leads and row.subscribed_at is None):
            problem = await sync_subscription(db, row.page_id, row.page_token_encrypted)
            if problem:
                problems.append(f"{row.name}: {problem}")
                row.status, row.last_error = "needs_attention", problem[:300]
            elif choice.leads:
                row.subscribed_at = now()
                if row.status == "needs_attention":
                    row.status, row.last_error = "active", None
    record(
        db,
        "plugin.meta_pages_saved",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={
            "connection_id": plugin.id,
            "pages": sum(1 for c in data.pages if c.leads),
        },
    )
    await db.flush()
    summary = await backfill(db, plugin) if data.backfill else None
    if problems and summary is not None:
        summary.detail = " ".join([*problems, summary.detail])
    return ms.PagesOut(pages=await pages_out(db, plugin), backfill=summary)


async def sync_subscription(db: AsyncSession, page_id: str, token_encrypted: str) -> str | None:
    """Keep the app's subscription to one Page as every company that uses it needs it: leadgen
    for leads, message fields for chats, nothing when nobody does. Returns a problem in words."""
    uses = (
        await db.execute(text("SELECT * FROM public.meta_page_uses(:p)"), {"p": page_id})
    ).first()
    fields = (LEAD_FIELDS if uses and uses.leads else []) + (
        CHAT_FIELDS if uses and uses.chats else []
    )
    token = meta_leads.decrypt(token_encrypted)
    try:
        if fields:
            await meta_leads.subscribe(token, page_id, fields)
        else:
            await meta_leads.unsubscribe(token, page_id)
    except MetaError as error:
        if error.kind == "permission":
            return (
                "Facebook did not let Janus subscribe to this Page: the person who connected "
                "needs full control of it (or the Moderate task for chats)."
            )
        return error.message
    return None


async def backfill(db: AsyncSession, plugin: PluginConnection) -> ms.BackfillOut:
    """Brings in the last 90 days of each switched-on form, carrying on where the last run
    stopped. Each lead is kept once (its lead id), so the webhook and the backfill never make
    two leads."""
    from janus_api.sources.ingest import store_event

    source = await db.scalar(
        select(SourceConnection).where(
            SourceConnection.plugin_connection_id == plugin.id,
            SourceConnection.kind == "webhook",
        )
    )
    if source is None or source.status != "connected":
        return ms.BackfillOut(received=0, more=False, detail="Not connected.")
    received, more, notes = 0, False, []
    pages = (
        await db.scalars(
            select(MetaPage).where(
                MetaPage.plugin_connection_id == plugin.id,
                MetaPage.leads.is_(True),
                MetaPage.status != "removed",
            )
        )
    ).all()
    for row in pages:
        token = meta_leads.decrypt(row.page_token_encrypted)
        forms = [str(f) for f in row.form_ids or []] or [
            str(f.get("id")) for f in row.forms or [] if isinstance(f, dict)
        ]
        states = dict(row.backfill or {})
        for form_id in forms:
            state = states.get(form_id) if isinstance(states.get(form_id), dict) else {}
            assert isinstance(state, dict)
            if state.get("done"):
                continue
            try:
                leads, state = await meta_leads.backfill_form(token, form_id, state)
            except MetaError as error:
                more = True
                if error.kind in ("token", "permission"):
                    row.status = "needs_attention"
                    row.last_error = (
                        "Janus cannot read this Page's leads: give Janus lead access in Meta "
                        "Business Suite → Settings → Leads access, or connect again as someone "
                        "with the Advertise task."
                    )
                    notes.append(f"{row.name}: {row.last_error}")
                    break
                notes.append(
                    "Meta asked Janus to slow down; press Bring in older leads later to carry on."
                    if error.kind == "rate"
                    else f"{row.name}: {error.message}"
                )
                break
            form_name = next(
                (
                    str(f.get("name") or "")
                    for f in row.forms or []
                    if isinstance(f, dict) and f.get("id") == form_id
                ),
                "",
            )
            for lead in leads:
                lead_id = str(lead.get("id") or "")
                if not lead_id.isdigit():
                    continue
                payload: dict[str, object] = {
                    "leadgen_id": lead_id,
                    "page_id": row.page_id,
                    "page_name": row.name,
                    "form_id": form_id,
                    "form_name": form_name,
                    "ad_id": str(lead.get("ad_id") or ""),
                    "created_time": str(lead.get("created_time") or ""),
                    "backfill": True,
                    "lead": lead,
                }
                outcome = await store_event(
                    db,
                    source,
                    payload,
                    json.dumps(payload, ensure_ascii=False).encode(),
                    meta_leads.event_key(lead_id),
                    strict_payload=False,
                )
                if not outcome.duplicate:
                    received += 1
            states[form_id] = state
            more = more or not state.get("done")
        row.backfill = states
        row.updated_at = now()
    await db.flush()
    if more and not notes:
        notes.append("More leads are waiting: press Bring in older leads to carry on.")
    detail = " ".join(notes) or (
        f"{received} lead{'s' if received != 1 else ''} from the last 90 days brought in."
        if received
        else "No leads from the last 90 days were waiting."
    )
    return ms.BackfillOut(received=received, more=more, detail=detail)


async def run_backfill(db: AsyncSession, actor: Actor, connection_id: int) -> ms.BackfillOut:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await _connection(db, actor, connection_id, change=True)
    return await backfill(db, plugin)


# ── Messenger and Instagram Direct channels ─────────────────────────────────────────────────


async def _chat_channels(
    db: AsyncSession, actor: Actor, purpose: str, page: dict[str, Any], info: dict[str, Any]
) -> list[ms.ChannelOut]:
    from janus_api.plugins.service import check_number
    from janus_api.whatsapp.service import link_plugin

    page_id = str(page.get("id") or "")
    token = page.get("access_token")
    name = str(page.get("name") or "")[:200]
    if not page_id.isdigit() or not isinstance(token, str) or not token:
        return []
    tasks = _tasks(page)
    if purpose == "instagram":
        ig = page.get("instagram_business_account")
        if not isinstance(ig, dict) or not str(ig.get("id") or "").isdigit():
            return []
        object_id = str(ig["id"])
        name = f"@{ig['username']}" if ig.get("username") else name
    else:
        object_id = page_id
    channel = purpose
    if not {"MODERATE", "MESSAGING", "MANAGE"} & set(tasks):
        return [
            ms.ChannelOut(
                connectionId=None,
                channel=channel,
                name=name,
                ok=False,
                detail="The person who connected cannot answer messages for this Page "
                "(needs the Moderate or Messaging task).",
            )
        ]
    key = meta_chat.account_key(channel, object_id)
    owner = (
        await db.execute(text("SELECT * FROM public.meta_chat_account(:a)"), {"a": key})
    ).first()
    if owner is not None and int(owner.tenant_id) != actor.session.tenant_id:
        return [
            ms.ChannelOut(
                connectionId=None,
                channel=channel,
                name=name,
                ok=False,
                detail="Already connected to another company in Janus; disconnect it there first.",
            )
        ]
    try:
        await check_number(db, actor, key)
    except ApiError as error:
        return [
            ms.ChannelOut(
                connectionId=None, channel=channel, name=name, ok=False, detail=error.message
            )
        ]
    row = await db.scalar(
        select(WhatsAppConnection).where(WhatsAppConnection.phone_number_id == key)
    )
    if row is not None:
        source = await db.get(SourceConnection, row.connection_id)
        assert source is not None
    else:
        source = SourceConnection(
            tenant_id=actor.session.tenant_id,
            name=f"{meta_chat.NAMES[channel]} – {name}"[:120],
            description=f"{meta_chat.NAMES[channel]} (connected with Facebook)",
            kind="oauth",
            preset="custom",
            field_mapping=[],
            public_key=random_token(),
            secret_encrypted=None,
            owner_id=actor.user.id,
            allowed_origins=[],
        )
        db.add(source)
        await db.flush()
        row = WhatsAppConnection(
            tenant_id=actor.session.tenant_id,
            connection_id=source.id,
            phone_number_id=key,
            is_default=False,
            channel=channel,
            provider=channel,
        )
        db.add(row)
    row.channel = row.provider = channel
    row.waba_id = page_id
    row.label = row.label or name[:80]
    row.display_phone = name[:80]
    row.verified_name = str(page.get("name") or name)[:200]
    row.access_token_encrypted = _encrypt(token)
    row.app_secret_encrypted = _encrypt(random_token())  # Our app's secret signs these webhooks.
    row.verify_token_hash = digest(random_token())
    row.webhook_verified_at = now()
    row.provider_config = {"page_id": page_id, "object_id": object_id}
    source.status = "connected"
    await db.flush()
    await link_plugin(db, row, source, actor.user.id)
    plugin = await db.get(PluginConnection, row.plugin_connection_id)
    if plugin is not None:
        # Who signed in, so their removing Janus from Facebook reaches this account too.
        plugin.config = {
            **(plugin.config or {}),
            "meta_user_id": str(info.get("user_id") or "")[:40],
        }
        plugin.last_error = plugin.last_error_at = None
    problem = await sync_subscription(db, page_id, row.access_token_encrypted)
    if problem:
        source.status = "available"
        from janus_api.plugins.service import sync_number

        await sync_number(db, row)
        if plugin is not None:
            plugin.last_error, plugin.last_error_at = problem[:300], now()
    detail = problem or (
        "Connected. New messages arrive in Chats; replies go out within Meta's reply window."
    )
    if not problem and channel == "instagram":
        detail += (
            " In the Instagram app, allow access to messages (Settings → Messages and story "
            "replies → Message controls → Connected tools)."
        )
    return [
        ms.ChannelOut(
            connectionId=str(row.plugin_connection_id) if row.plugin_connection_id else None,
            channel=channel,
            name=name,
            ok=problem is None,
            detail=detail,
        )
    ]


async def after_disconnect(
    db: AsyncSession, plugin: PluginConnection, number: WhatsAppConnection | None
) -> None:
    """A Meta account was disconnected: each Page it used keeps only the webhooks some other
    account still needs (Meta's subscription is per app and Page, shared by every company)."""
    await db.flush()
    if number is not None and number.channel in meta_chat.CHANNELS:
        await sync_subscription(db, number.waba_id, number.access_token_encrypted)
        return
    for row in (
        await db.scalars(select(MetaPage).where(MetaPage.plugin_connection_id == plugin.id))
    ).all():
        if row.leads:
            await sync_subscription(db, row.page_id, row.page_token_encrypted)
