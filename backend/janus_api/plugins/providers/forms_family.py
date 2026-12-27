"""Google Sheets, Google Forms (through its sheet) and Typeform: connecting, setup, the worker job,
and what Plugins' shared screens ask of them (health words, disconnect, test).

Each connection is one plugin_connections row with one inbound endpoint (source_connections,
kind webhook, preset google_sheets or typeform) so receipts, the sync log, retries and routes work
as for every other plugin. The endpoint is never reachable through the generic webhook door
(sources/ingest.OWN_RECEIVER): Sheets rows arrive through the worker's poll, Typeform responses
through /v1/ingest/typeform/{key}, checked against Typeform's signature.

One Google sheet (and tab) is one connection: its own health, cursor, mapping and CRM switches.
"Add another sheet" reuses the same Google sign-in, so the admin signs in once per Google account.
"""

import json
import logging
import random
from collections import deque
from datetime import datetime, timedelta
from time import monotonic
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.security import now, random_token
from janus_api.core.tenancy import set_context
from janus_api.org.service import lock_workspace
from janus_api.plugins import schemas as plugin_schemas
from janus_api.plugins.models import PluginConnection, PluginRoute
from janus_api.plugins.providers import forms_oauth
from janus_api.plugins.providers import google_sheets as gs
from janus_api.plugins.providers import typeform as tf
from janus_api.plugins.providers.forms_oauth import seal_secret, unseal_secret
from janus_api.sources.models import SourceConnection

GOOGLE = frozenset({"google_sheets", "google_forms"})
PLUGINS = GOOGLE | {"typeform"}
NAMES = {"google_sheets": "Google Sheets", "google_forms": "Google Forms", "typeform": "Typeform"}
# Lead fields an endpoint maps from the event Janus builds (lead fields are already on top).
MAPPING = [
    {"rawField": key, "mapsTo": key}
    for key in ("name", "email", "phone", "company", "requirement", "campaign", "owner_email")
]
log = logging.getLogger("janus")


google_missing = gs.missing
typeform_missing = tf.missing


def _iso(value: datetime) -> str:
    return value.isoformat()


def _when(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


# ── Records ───────────────────────────────────────────────────────────────────────────────────


async def _plugin(
    db: AsyncSession,
    actor: Actor,
    connection_id: int,
    kinds: frozenset[str] | set[str],
    *,
    change: bool = False,
) -> PluginConnection:
    from janus_api.plugins.service import get_plugin

    plugin = await get_plugin(db, actor, connection_id, change=change)
    if plugin.plugin not in kinds:
        raise ApiError("not_found", "Connection not found.", 404)
    return plugin


async def _source(db: AsyncSession, plugin: PluginConnection) -> SourceConnection | None:
    source: SourceConnection | None = await db.scalar(
        select(SourceConnection)
        .where(
            SourceConnection.tenant_id == plugin.tenant_id,
            SourceConnection.plugin_connection_id == plugin.id,
        )
        .order_by(SourceConnection.id)
        .limit(1)
    )
    return source


async def _new_connection(
    db: AsyncSession,
    actor: Actor,
    plugin_key: str,
    label: str,
    crm_id: int | None,
    *,
    preset: str,
    secret: str | None = None,
) -> PluginConnection:
    from janus_api.plugins.service import adopt_source, scope_of, validate_crm

    tenant_id, user_id = actor.session.tenant_id, actor.user.id
    crm_id = await validate_crm(db, await scope_of(db, actor), crm_id)
    source = SourceConnection(
        tenant_id=tenant_id,
        crm_id=None,
        name=label[:120],
        description=NAMES[plugin_key],
        kind="webhook",
        preset=preset,
        field_mapping=MAPPING,
        allowed_origins=[],
        event_id_field=None,
        public_key=random_token(),
        secret_encrypted=seal_secret(secret) if secret else None,
        owner_id=user_id,
        status="connected",
    )
    db.add(source)
    await db.flush()
    plugin = await adopt_source(
        db, source, user_id=user_id, crm_id=crm_id, label=label, plugin_key=plugin_key
    )
    route = await db.scalar(select(PluginRoute).where(PluginRoute.connection_id == plugin.id))
    if route is not None:
        route.source_label = NAMES[plugin_key]
    return plugin


def _attention(plugin: PluginConnection, words: str | None) -> None:
    config = dict(plugin.config or {})
    if words:
        config["attention"] = words[:300]
        plugin.status = "needs_attention"
    else:
        config.pop("attention", None)
        if plugin.status == "needs_attention":
            plugin.status = "connected"
    plugin.config = config


def attention_words(plugin: PluginConnection) -> str | None:
    """What Plugins' health line says while setup is unfinished or the provider needs a hand."""
    value = (plugin.config or {}).get("attention")
    return str(value) if value else None


def _store_tokens(plugin: PluginConnection, access: str, expires_in: object) -> None:
    seconds = expires_in if isinstance(expires_in, int) else 3600
    plugin.credentials_encrypted = seal_secret(json.dumps({"access_token": access}))
    config = dict(plugin.config or {})
    # The access token's expiry lives in config: token_expires_at is for a sign-in that will
    # truly end (Plugins warns a week ahead), and these tokens are renewed by Janus itself.
    config["access_expires_at"] = _iso(now() + timedelta(seconds=seconds))
    plugin.config = config


def _access(plugin: PluginConnection) -> str | None:
    raw = unseal_secret(plugin.credentials_encrypted)
    if not raw:
        return None
    try:
        return str(json.loads(raw).get("access_token") or "") or None
    except ValueError:
        return None


# ── Google: sign in ───────────────────────────────────────────────────────────────────────────


async def google_start(db: AsyncSession, actor: Actor, data: Any) -> dict[str, str]:
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    if google_missing():
        raise ApiError("plugin_unavailable", google_missing() or "", 422)
    extra: dict[str, Any] = {"label": data.label, "crmId": data.crmId}
    hint = None
    if data.connectionId is not None:
        plugin = await _plugin(db, actor, data.connectionId, GOOGLE, change=True)
        extra["connectionId"] = plugin.id
        hint = (plugin.config or {}).get("account_email")
    verifier, challenge = forms_oauth.pkce_pair()
    state = forms_oauth.seal(
        forms_oauth.State(actor.session.tenant_id, actor.user.id, data.plugin, verifier, extra)
    )
    return {"authorizeUrl": gs.authorize_url(state, challenge, hint if hint else None)}


async def google_finish(db: AsyncSession, actor: Actor, data: Any, ip: str) -> dict[str, str]:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    state = forms_oauth.open_state(
        data.state, tenant_id=tenant_id, user_id=actor.user.id, plugins=set(GOOGLE)
    )
    tokens = await gs.exchange(data.code, state.verifier)
    account = gs.account_of(tokens)
    existing = state.extra.get("connectionId")
    if existing:
        plugin = await _plugin(db, actor, int(existing), GOOGLE, change=True)
        old = (plugin.config or {}).get("account_sub")
        if old and account.get("sub") and old != account["sub"]:
            raise ApiError(
                "google_other_account",
                f"Sign in with {(plugin.config or {}).get('account_email') or 'the same account'}"
                ", the Google account this sheet was connected with.",
                409,
            )
        for source in await _sources(db, plugin):
            source.status = "connected"
        plugin.status = "connected"
    else:
        plugin = await _new_connection(
            db,
            actor,
            state.plugin,
            str(state.extra.get("label") or NAMES[state.plugin])[:120],
            state.extra.get("crmId"),
            preset="google_sheets",
        )
    plugin.refresh_token_encrypted = seal_secret(str(tokens["refresh_token"]))
    _store_tokens(plugin, str(tokens["access_token"]), tokens.get("expires_in"))
    config = dict(plugin.config or {})
    config.update({"account_email": account.get("email"), "account_sub": account.get("sub")})
    plugin.config = config
    plugin.token_expires_at = None
    plugin.last_error = None
    if config.get("setup") == "ready":
        config["next_run_at"] = _iso(now())
        _attention(plugin, None)
    else:
        _attention(plugin, "Signed in. Pick the sheet and say which columns are which.")
    plugin.updated_at = now()
    record(
        db,
        "plugin.signed_in",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": plugin.plugin},
    )
    await db.flush()
    return {"connectionId": str(plugin.id), "plugin": plugin.plugin}


async def _sources(db: AsyncSession, plugin: PluginConnection) -> list[SourceConnection]:
    return list(
        (
            await db.scalars(
                select(SourceConnection).where(
                    SourceConnection.tenant_id == plugin.tenant_id,
                    SourceConnection.plugin_connection_id == plugin.id,
                )
            )
        ).all()
    )


async def google_another(
    db: AsyncSession, actor: Actor, connection_id: int, data: Any
) -> dict[str, str]:
    """Another sheet from the same Google account: no second sign-in."""
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    base = await _plugin(db, actor, connection_id, GOOGLE)
    if base.status == "disconnected" or not base.refresh_token_encrypted:
        raise ApiError("not_connected", "Sign in with Google again first.", 409)
    plugin = await _new_connection(
        db, actor, data.plugin or base.plugin, data.label, data.crmId, preset="google_sheets"
    )
    plugin.refresh_token_encrypted = base.refresh_token_encrypted
    plugin.credentials_encrypted = base.credentials_encrypted
    config = {
        k: v
        for k, v in (base.config or {}).items()
        if k in ("account_email", "account_sub", "access_expires_at")
    }
    plugin.config = config
    _attention(plugin, "Pick the sheet and say which columns are which.")
    await db.flush()
    return {"connectionId": str(plugin.id), "plugin": plugin.plugin}


async def _fresh_google_token(plugin: PluginConnection) -> str:
    """A working access token, refreshed when it ends within five minutes."""
    access = _access(plugin)
    ends = _when((plugin.config or {}).get("access_expires_at"))
    if access and ends and ends > now() + timedelta(minutes=5):
        return access
    refresh_token = unseal_secret(plugin.refresh_token_encrypted)
    if not refresh_token:
        raise gs.GoogleError("auth")
    tokens = await gs.refresh(refresh_token)
    _store_tokens(plugin, str(tokens["access_token"]), tokens.get("expires_in"))
    return str(tokens["access_token"])


def _google_words(error: gs.GoogleError, plugin: PluginConnection) -> str:
    sheet = (plugin.config or {}).get("spreadsheet_title") or "the sheet"
    return {
        "auth": "Google sign-in no longer works (access removed, password changed, or the "
        "Janus app is still in Google's test mode, where sign-ins end after 7 days). Sign in "
        "with Google again.",
        "forbidden": f"Janus can no longer open {sheet}: it was unshared, moved or access was "
        "removed. Pick the sheet again.",
        "not_found": f"{sheet} is not there any more (deleted or in the bin). Pick another.",
        "bad_range": f"The tab {(plugin.config or {}).get('tab')!r} is not in {sheet} any more.",
        "rate_limited": "Google asked Janus to slow down; reading again shortly.",
        "unavailable": "Google did not answer; reading again shortly.",
    }.get(error.kind, "Google did not answer; reading again shortly.")


async def _google_call(plugin: PluginConnection, call: Any) -> Any:
    """Runs a Sheets call for an admin's screen, with the sign-in kept fresh."""
    try:
        token = await _fresh_google_token(plugin)
        return await call(token)
    except gs.GoogleError as error:
        if error.kind == "auth":
            _attention(plugin, _google_words(error, plugin))
        status = 429 if error.kind == "rate_limited" else 409 if error.kind == "auth" else 422
        raise ApiError(f"google_{error.kind}", _google_words(error, plugin), status) from error


# ── Google: pick and map the sheet ────────────────────────────────────────────────────────────


async def google_detail(db: AsyncSession, actor: Actor, connection_id: int) -> dict[str, Any]:
    plugin = await _plugin(db, actor, connection_id, GOOGLE)
    c = dict(plugin.config or {})
    return {
        "connectionId": str(plugin.id),
        "plugin": plugin.plugin,
        "accountEmail": c.get("account_email"),
        "signedIn": bool(plugin.refresh_token_encrypted) and plugin.status != "disconnected",
        "setup": c.get("setup") or "pick_sheet",
        "spreadsheetId": c.get("spreadsheet_id"),
        "spreadsheetTitle": c.get("spreadsheet_title"),
        "sheetId": c.get("sheet_id"),
        "tab": c.get("tab"),
        "headerRow": c.get("header_row"),
        "columns": c.get("columns") or [],
        "start": c.get("start"),
        "cursor": c.get("cursor"),
        "lastPollAt": c.get("last_poll_at"),
        "lastPollRows": c.get("last_poll_rows"),
        "nextRunAt": c.get("next_run_at"),
        "attention": c.get("attention"),
        "targets": list(gs.TARGETS),
    }


async def google_picker(db: AsyncSession, actor: Actor, connection_id: int) -> dict[str, Any]:
    """What the browser needs to open the Google Picker for this account: a short-lived token
    that can only see files picked for Janus (drive.file), the Picker key and the app id."""
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    plugin = await _plugin(db, actor, connection_id, GOOGLE, change=True)
    if google_missing():
        raise ApiError("plugin_unavailable", google_missing() or "", 422)
    token = await _google_call(plugin, lambda t: _same(t))
    s = get_settings()
    return {
        "accessToken": token,
        "developerKey": s.google_picker_api_key,
        "appId": s.google_app_id,
        "accountEmail": (plugin.config or {}).get("account_email"),
    }


async def _same(value: str) -> str:
    return value


async def google_pick(
    db: AsyncSession, actor: Actor, connection_id: int, data: Any
) -> dict[str, Any]:
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    plugin = await _plugin(db, actor, connection_id, GOOGLE, change=True)
    meta = await _google_call(plugin, lambda t: gs.spreadsheet(t, data.spreadsheetId))
    if not meta["tabs"]:
        raise ApiError("google_no_tabs", "That spreadsheet has no tabs Janus can read.", 422)
    config = dict(plugin.config or {})
    config["picked"] = {"spreadsheet_id": data.spreadsheetId, "title": meta["title"]}
    plugin.config = config
    await db.flush()
    return {"spreadsheetId": data.spreadsheetId, "title": meta["title"], "tabs": meta["tabs"]}


def _picked(plugin: PluginConnection, spreadsheet_id: str) -> dict[str, Any]:
    config = plugin.config or {}
    picked = config.get("picked") or {}
    if picked.get("spreadsheet_id") == spreadsheet_id:
        return dict(picked)
    if config.get("spreadsheet_id") == spreadsheet_id:
        return {"spreadsheet_id": spreadsheet_id, "title": config.get("spreadsheet_title")}
    raise ApiError("google_not_picked", "Pick the sheet in the Google window first.", 422)


async def _tab(plugin: PluginConnection, spreadsheet_id: str, sheet_id: int) -> dict[str, Any]:
    meta = await _google_call(plugin, lambda t: gs.spreadsheet(t, spreadsheet_id))
    tab = next((t for t in meta["tabs"] if t["sheetId"] == sheet_id), None)
    if tab is None:
        raise ApiError("google_no_tab", "That tab is not in the sheet any more.", 422)
    return {**tab, "spreadsheetTitle": meta["title"]}


async def google_preview(
    db: AsyncSession, actor: Actor, connection_id: int, data: Any
) -> dict[str, Any]:
    """The tab's first rows, the header row Janus found and the columns it suggests."""
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    plugin = await _plugin(db, actor, connection_id, GOOGLE)
    _picked(plugin, data.spreadsheetId)
    tab = await _tab(plugin, data.spreadsheetId, data.sheetId)
    rows = (
        await _google_call(
            plugin, lambda t: gs.read(t, data.spreadsheetId, [gs.a1(tab["title"], 1, 15)])
        )
    )[0]
    header_row = data.headerRow or gs.detect_header(rows)
    headers = rows[header_row - 1] if len(rows) >= header_row else []
    if not any(headers):
        raise ApiError(
            "google_empty_tab", "That tab is empty. Add a header row (Name, Phone…) first.", 422
        )
    width = max([len(headers)] + [len(r) for r in rows])
    headers = [*headers, *[""] * (width - len(headers))]
    return {
        "tab": tab["title"],
        "sheetId": tab["sheetId"],
        "headerRow": header_row,
        "headers": headers,
        "sample": [[*r, *[""] * (width - len(r))] for r in rows[header_row : header_row + 5]],
        "suggested": gs.suggest(headers),
        "targets": list(gs.TARGETS),
    }


async def _scan_to_end(
    plugin: PluginConnection, spreadsheet_id: str, tab: str, header_row: int
) -> dict[int, list[str]]:
    """Every row under the header, page by page (for "only new rows from now")."""
    rows: dict[int, list[str]] = {}
    first = header_row + 1
    for _ in range(20):
        page_size = 5000
        page = (
            await _google_call(
                plugin, lambda t, f=first: gs.read(t, spreadsheet_id, [gs.a1(tab, f, f + 4999)])
            )
        )[0]
        for offset, row in enumerate(page):
            rows[first + offset] = row
        if len(page) < page_size:
            return rows
        first += page_size
    raise ApiError(
        "google_sheet_too_big",
        "That tab has more than 100,000 rows. Start a fresh tab for new leads and pick that.",
        422,
    )


async def google_setup(
    db: AsyncSession, actor: Actor, connection_id: int, data: Any, ip: str
) -> dict[str, Any]:
    """Saves the sheet, tab, header row and column mapping. "new" starts after the last row
    there now; "existing" brings in the rows already there too (a few hundred at a time)."""
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    plugin = await _plugin(db, actor, connection_id, GOOGLE, change=True)
    picked = _picked(plugin, data.spreadsheetId)
    columns = [
        {"header": c.header.strip()[:200], "target": c.target}
        for c in data.columns
        if c.target and c.header.strip()
    ]
    targets = [c["target"] for c in columns]
    if len(targets) != len(set(targets)):
        raise ApiError("duplicate_target", "Each lead field can come from one column only.", 422)
    if "phone" not in targets and "email" not in targets:
        raise ApiError(
            "missing_contact", "Choose the column with the phone number or the email.", 422
        )
    tab = await _tab(plugin, data.spreadsheetId, data.sheetId)
    config = dict(plugin.config or {})
    same_place = (
        config.get("setup") == "ready"
        and config.get("spreadsheet_id") == data.spreadsheetId
        and config.get("sheet_id") == data.sheetId
        and config.get("header_row") == data.headerRow
    )
    config.update(
        {
            "setup": "ready",
            "spreadsheet_id": data.spreadsheetId,
            "spreadsheet_title": tab["spreadsheetTitle"] or picked.get("title"),
            "sheet_id": data.sheetId,
            "tab": tab["title"],
            "header_row": data.headerRow,
            "columns": columns,
        }
    )
    config.pop("picked", None)
    if not same_place or data.start is not None:
        start = data.start or "new"
        config["start"] = start
        config["failures"] = 0
        if start == "existing":
            config.update(cursor=data.headerRow, seen=[])
        else:
            rows = await _scan_to_end(plugin, data.spreadsheetId, tab["title"], data.headerRow)
            headers = (
                await _google_call(
                    plugin,
                    lambda t: gs.read(
                        t, data.spreadsheetId, [gs.a1(tab["title"], data.headerRow, data.headerRow)]
                    ),
                )
            )[0]
            positions = gs.resolve(headers[0] if headers else [], columns)
            stamp = gs.timestamp_column(headers[0] if headers else [])
            last = max((n for n, r in rows.items() if any(r)), default=data.headerRow)
            config.update(
                cursor=last,
                seen=[
                    gs.memory(r, positions, stamp)
                    for n, r in sorted(rows.items())
                    if n > last - gs.LOOKBACK and gs.reachable(r, positions)
                ],
            )
    config["next_run_at"] = _iso(now())
    config.pop("lease_until", None)
    plugin.config = config
    _attention(plugin, None)
    if plugin.label in (NAMES[plugin.plugin], "Google Sheets", "Google Forms"):
        plugin.label = f"{config['spreadsheet_title'] or NAMES[plugin.plugin]} – {tab['title']}"[
            :120
        ]
        for source in await _sources(db, plugin):
            source.name = plugin.label
    plugin.updated_at = now()
    record(
        db,
        "plugin.sheet_set_up",
        user_id=actor.user.id,
        tenant_id=actor.session.tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "start": str(config.get("start"))},
    )
    await db.flush()
    return await google_detail(db, actor, connection_id)


async def google_poll_now(db: AsyncSession, actor: Actor, connection_id: int) -> dict[str, Any]:
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    plugin = await _plugin(db, actor, connection_id, GOOGLE, change=True)
    config = dict(plugin.config or {})
    if config.get("setup") != "ready" or plugin.status == "disconnected":
        raise ApiError("not_ready", "Finish setting up the sheet first.", 409)
    last = _when(config.get("last_poll_at"))
    if last and last > now() - timedelta(seconds=30):
        raise ApiError("too_soon", "Janus read it under a minute ago. Try again shortly.", 429)
    config["next_run_at"] = _iso(now())
    config.pop("lease_until", None)
    plugin.config = config
    await db.flush()
    return await google_detail(db, actor, connection_id)


# ── Typeform ──────────────────────────────────────────────────────────────────────────────────


async def typeform_start(db: AsyncSession, actor: Actor, data: Any) -> dict[str, str]:
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    if typeform_missing():
        raise ApiError("plugin_unavailable", typeform_missing() or "", 422)
    extra: dict[str, Any] = {"label": data.label, "crmId": data.crmId, "region": data.region}
    if data.connectionId is not None:
        plugin = await _plugin(db, actor, data.connectionId, {"typeform"}, change=True)
        extra["connectionId"] = plugin.id
    state = forms_oauth.seal(
        forms_oauth.State(actor.session.tenant_id, actor.user.id, "typeform", "", extra)
    )
    return {"authorizeUrl": tf.authorize_url(state)}


def _typeform_tokens(plugin: PluginConnection, tokens: dict[str, Any]) -> None:
    _store_tokens(plugin, str(tokens["access_token"]), tokens.get("expires_in") or 7 * 86400)
    if tokens.get("refresh_token"):
        plugin.refresh_token_encrypted = seal_secret(str(tokens["refresh_token"]))
    config = dict(plugin.config or {})
    ends = _when(config.get("access_expires_at")) or now() + timedelta(days=7)
    # Renewed a day before the week is up (every refresh also replaces the refresh token).
    config["next_run_at"] = _iso(max(now() + timedelta(hours=1), ends - timedelta(days=1)))
    config.pop("lease_until", None)
    plugin.config = config


async def typeform_finish(db: AsyncSession, actor: Actor, data: Any, ip: str) -> dict[str, str]:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    state = forms_oauth.open_state(
        data.state, tenant_id=tenant_id, user_id=actor.user.id, plugins={"typeform"}
    )
    tokens = await tf.exchange(data.code)
    existing = state.extra.get("connectionId")
    if existing:
        plugin = await _plugin(db, actor, int(existing), {"typeform"}, change=True)
        for source in await _sources(db, plugin):
            source.status = "connected"
        plugin.status = "connected"
    else:
        plugin = await _new_connection(
            db,
            actor,
            "typeform",
            str(state.extra.get("label") or "Typeform")[:120],
            state.extra.get("crmId"),
            preset="typeform",
            secret=random_token(),
        )
    config = dict(plugin.config or {})
    config["region"] = "eu" if state.extra.get("region") == "eu" else "us"
    plugin.config = config
    _typeform_tokens(plugin, tokens)
    plugin.last_error = None
    forms = (plugin.config or {}).get("forms") or []
    if existing and forms:
        await _register_webhooks(db, plugin, [f["id"] for f in forms])
        _attention(plugin, None)
    else:
        _attention(plugin, "Signed in. Choose which forms send leads.")
    record(
        db,
        "plugin.signed_in",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "plugin": "typeform"},
    )
    await db.flush()
    return {"connectionId": str(plugin.id), "plugin": plugin.plugin}


async def _typeform_token(plugin: PluginConnection) -> str:
    access = _access(plugin)
    ends = _when((plugin.config or {}).get("access_expires_at"))
    if access and ends and ends > now() + timedelta(minutes=5):
        return access
    refresh_token = unseal_secret(plugin.refresh_token_encrypted)
    if not refresh_token:
        raise tf.TypeformError("auth")
    tokens = await tf.refresh(refresh_token)
    _typeform_tokens(plugin, tokens)
    return str(tokens["access_token"])


TYPEFORM_WORDS = {
    "auth": "Typeform sign-in no longer works. Sign in with Typeform again.",
    "forbidden": "Typeform refused: the signed-in person may no longer manage that form.",
    "not_found": "That form is not in the Typeform account any more.",
    "rate_limited": "Typeform asked Janus to slow down. Try again in a minute.",
    "unavailable": "Typeform did not answer. Try again in a minute.",
}


async def _typeform_call(plugin: PluginConnection, call: Any) -> Any:
    try:
        token = await _typeform_token(plugin)
        return await call(token, (plugin.config or {}).get("region", "us"))
    except tf.TypeformError as error:
        if error.kind == "auth":
            _attention(plugin, TYPEFORM_WORDS["auth"])
        status = 429 if error.kind == "rate_limited" else 409 if error.kind == "auth" else 422
        raise ApiError(f"typeform_{error.kind}", TYPEFORM_WORDS[error.kind], status) from error


def _hook_url(source: SourceConnection) -> str:
    base = str(get_settings().public_api_url).rstrip("/")
    return f"{base}/v1/ingest/typeform/{source.public_key}"


def _tag(plugin: PluginConnection) -> str:
    return f"janus-{plugin.id}"


async def _register_webhooks(
    db: AsyncSession, plugin: PluginConnection, form_ids: list[str]
) -> None:
    from janus_api.sources.service import webhook_secret

    source = await _source(db, plugin)
    if source is None:
        raise ApiError("not_found", "Connection not found.", 404)
    secret = webhook_secret(source)
    for form_id in form_ids:
        await _typeform_call(
            plugin,
            lambda t, r, f=form_id: tf.put_webhook(
                t, r, f, _tag(plugin), _hook_url(source), secret
            ),
        )


async def typeform_detail(db: AsyncSession, actor: Actor, connection_id: int) -> dict[str, Any]:
    plugin = await _plugin(db, actor, connection_id, {"typeform"})
    c = dict(plugin.config or {})
    return {
        "connectionId": str(plugin.id),
        "region": c.get("region", "us"),
        "signedIn": bool(plugin.refresh_token_encrypted or plugin.credentials_encrypted)
        and plugin.status != "disconnected",
        "forms": c.get("forms") or [],
        "backfilled": c.get("backfilled") or {},
        "attention": c.get("attention"),
        "targets": list(tf.TARGETS),
    }


async def typeform_forms(
    db: AsyncSession, actor: Actor, connection_id: int
) -> list[dict[str, Any]]:
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    plugin = await _plugin(db, actor, connection_id, {"typeform"})
    listed = await _typeform_call(plugin, tf.forms)
    chosen = {f["id"] for f in (plugin.config or {}).get("forms") or []}
    await db.flush()
    return [{**f, "selected": f["id"] in chosen} for f in listed]


async def typeform_fields(
    db: AsyncSession, actor: Actor, connection_id: int, form_id: str
) -> dict[str, Any]:
    await lock_workspace(db, actor.session.tenant_id, actor.user.id, "sources:manage")
    plugin = await _plugin(db, actor, connection_id, {"typeform"})
    form = await _typeform_call(plugin, lambda t, r: tf.form_fields(t, r, form_id))
    await db.flush()
    saved = next((f for f in (plugin.config or {}).get("forms") or [] if f["id"] == form_id), None)
    columns = tf.suggest(form["fields"])
    if saved:
        chosen = {c["ref"]: c.get("target") for c in saved.get("columns") or []}
        columns = [{**c, "target": chosen.get(c["ref"], c["target"])} for c in columns]
    return {"id": form_id, "title": form["title"], "columns": columns, "hidden": form["hidden"]}


async def typeform_save(
    db: AsyncSession, actor: Actor, connection_id: int, data: Any, ip: str
) -> dict[str, Any]:
    """The forms that send leads (and their answers' mapping). Janus registers its webhook on
    each new one, removes it from each dropped one, and brings in each new form's responses of
    the last 30 days if asked."""
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await _plugin(db, actor, connection_id, {"typeform"}, change=True)
    if plugin.status == "disconnected":
        raise ApiError("not_connected", "Sign in with Typeform again first.", 409)
    before = {f["id"]: f for f in (plugin.config or {}).get("forms") or []}
    after: list[dict[str, Any]] = []
    for form in data.forms:
        targets = [c.target for c in form.columns if c.target]
        if len(targets) != len(set(targets)):
            raise ApiError(
                "duplicate_target", f"{form.title}: each lead field from one question only.", 422
            )
        if "phone" not in targets and "email" not in targets:
            raise ApiError(
                "missing_contact",
                f"{form.title}: choose the question that asks for the phone number or email.",
                422,
            )
        after.append(
            {
                "id": form.id,
                "title": form.title[:200],
                "columns": [
                    {"ref": c.ref, "title": c.title[:200], "target": c.target}
                    for c in form.columns
                    if c.target
                ],
            }
        )
    added = [f["id"] for f in after if f["id"] not in before]
    dropped = [fid for fid in before if fid not in {f["id"] for f in after}]
    await _register_webhooks(db, plugin, added)
    for form_id in dropped:
        await _typeform_call(
            plugin, lambda t, r, f=form_id: tf.delete_webhook(t, r, f, _tag(plugin))
        )
    config = dict(plugin.config or {})
    config["forms"] = after
    plugin.config = config
    _attention(plugin, None if after else "Choose which forms send leads.")
    imported = 0
    if data.backfill and added:
        imported = await _typeform_backfill(db, plugin, [f for f in after if f["id"] in added])
    record(
        db,
        "plugin.forms_chosen",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, "forms": len(after), "backfilled": imported},
    )
    await db.flush()
    return {**await typeform_detail(db, actor, connection_id), "imported": imported}


async def _typeform_backfill(
    db: AsyncSession, plugin: PluginConnection, forms: list[dict[str, Any]]
) -> int:
    from janus_api.sources.ingest import store_event

    source = await _source(db, plugin)
    if source is None:
        return 0
    count = 0
    config = dict(plugin.config or {})
    done = dict(config.get("backfilled") or {})
    for form in forms:
        responses = await _typeform_call(
            plugin, lambda t, r, f=form["id"]: tf.recent_responses(t, r, f)
        )
        for response in reversed(responses):  # oldest first, so the CRM reads in order
            token = str(response.get("token") or response.get("response_id") or "")
            if not token:
                continue
            payload = tf.shape(response, form)
            body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
            receipt = await store_event(
                db, source, payload, body, tf.receipt_key(token), strict_payload=False
            )
            count += 0 if receipt.duplicate else 1
        done[form["id"]] = len(responses)
    config = dict(plugin.config or {})
    config["backfilled"] = done
    plugin.config = config
    return count


async def typeform_receive(db: AsyncSession, public_key: str, request: Any) -> int:
    """A Typeform delivery: checked against its signature, then kept for the worker. Answers
    fast (Typeform gives up after 30 seconds and retries)."""
    from janus_api.sources.ingest import parse_json, read_body, resolve_connection, store_event
    from janus_api.sources.service import webhook_secret

    body = await read_body(request)
    source = await resolve_connection(db, public_key, "webhook")
    if source.preset != "typeform" or source.plugin_connection_id is None:
        raise ApiError("not_found", "Source not found.", 404)
    signature = request.headers.get("Typeform-Signature", "")
    if not signature or not tf.verify(webhook_secret(source), body, signature):
        raise ApiError("invalid_signature", "Invalid webhook signature.", 401)
    event = parse_json(body)
    if event.get("event_type") != "form_response":
        return 200
    response = event.get("form_response")
    if not isinstance(response, dict):
        raise ApiError("invalid_payload", "form_response is missing.", 422)
    plugin = await db.get(PluginConnection, source.plugin_connection_id)
    forms = {f["id"]: f for f in ((plugin.config if plugin else None) or {}).get("forms") or []}
    form = forms.get(str(response.get("form_id", "")))
    if form is None:
        # A form that was dropped from Janus: acknowledged so Typeform stops retrying.
        return 200
    token = str(response.get("token") or "")
    if not token:
        raise ApiError("invalid_payload", "The response token is missing.", 422)
    payload = tf.shape(response, form)
    clean = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    await store_event(db, source, payload, clean, tf.receipt_key(token), strict_payload=False)
    return 200


# ── What the shared Plugins screens ask ───────────────────────────────────────────────────────


async def on_disconnect(db: AsyncSession, plugin: PluginConnection) -> None:
    """Stops polling, removes Janus's Typeform webhooks, revokes the Google grant unless another
    of this company's sheets still uses that Google account, and forgets the tokens."""
    config = dict(plugin.config or {})
    if plugin.plugin == "typeform":
        for form in config.get("forms") or []:
            try:
                await _typeform_call(
                    plugin, lambda t, r, f=form["id"]: tf.delete_webhook(t, r, f, _tag(plugin))
                )
            except ApiError:
                log.info(json.dumps({"event": "typeform_webhook_left", "connection": plugin.id}))
    elif plugin.plugin in GOOGLE:
        sub = config.get("account_sub")
        others = (
            await db.scalars(
                select(PluginConnection).where(
                    PluginConnection.tenant_id == plugin.tenant_id,
                    PluginConnection.plugin.in_(tuple(GOOGLE)),
                    PluginConnection.id != plugin.id,
                    PluginConnection.status != "disconnected",
                )
            )
        ).all()
        shared = any((o.config or {}).get("account_sub") == sub for o in others if sub)
        token = unseal_secret(plugin.refresh_token_encrypted)
        if token and not shared:
            await gs.revoke(token)
    for key in ("next_run_at", "lease_until", "attention", "access_expires_at"):
        config.pop(key, None)
    plugin.config = config
    plugin.credentials_encrypted = None
    plugin.refresh_token_encrypted = None


def reconnect_refusal(plugin: PluginConnection) -> str | None:
    if plugin.plugin in PLUGINS:
        return (
            f"Sign in with {'Google' if plugin.plugin in GOOGLE else 'Typeform'} again to "
            "reconnect: use the Sign in again button on this account."
        )
    return None


async def test_checks(db: AsyncSession, plugin: PluginConnection) -> list[plugin_schemas.TestCheck]:
    checks: list[plugin_schemas.TestCheck] = []
    if plugin.plugin in GOOGLE:
        config = plugin.config or {}
        try:
            token = await _fresh_google_token(plugin)
            checks.append(
                plugin_schemas.TestCheck(
                    name="Google sign-in",
                    ok=True,
                    detail=f"Works for {config.get('account_email') or 'the Google account'}",
                )
            )
        except gs.GoogleError as error:
            checks.append(
                plugin_schemas.TestCheck(
                    name="Google sign-in", ok=False, detail=_google_words(error, plugin)
                )
            )
            return checks
        if config.get("setup") != "ready":
            checks.append(
                plugin_schemas.TestCheck(name="Sheet", ok=False, detail="No sheet picked yet.")
            )
            return checks
        try:
            await gs.spreadsheet(token, str(config.get("spreadsheet_id")))
            checks.append(
                plugin_schemas.TestCheck(
                    name="Sheet",
                    ok=True,
                    detail=f"{config.get('spreadsheet_title')} / {config.get('tab')} opens",
                )
            )
        except gs.GoogleError as error:
            checks.append(
                plugin_schemas.TestCheck(
                    name="Sheet", ok=False, detail=_google_words(error, plugin)
                )
            )
    elif plugin.plugin == "typeform":
        try:
            listed = await _typeform_call(plugin, tf.forms)
            checks.append(
                plugin_schemas.TestCheck(
                    name="Typeform sign-in", ok=True, detail=f"Sees {len(listed)} forms"
                )
            )
        except ApiError as error:
            checks.append(
                plugin_schemas.TestCheck(name="Typeform sign-in", ok=False, detail=error.message)
            )
        chosen = (plugin.config or {}).get("forms") or []
        checks.append(
            plugin_schemas.TestCheck(
                name="Forms",
                ok=bool(chosen),
                detail=f"{len(chosen)} sending leads" if chosen else "No form chosen yet.",
            )
        )
    return checks


# ── The worker ────────────────────────────────────────────────────────────────────────────────

# Google allows 300 reads a minute per project; this worker keeps well under that on its own.
_GOOGLE_CALLS: deque[float] = deque()
GOOGLE_PER_MINUTE = 200


def _google_budget(calls: int = 2) -> bool:
    edge = monotonic() - 60
    while _GOOGLE_CALLS and _GOOGLE_CALLS[0] < edge:
        _GOOGLE_CALLS.popleft()
    if len(_GOOGLE_CALLS) + calls > GOOGLE_PER_MINUTE:
        return False
    _GOOGLE_CALLS.extend([monotonic()] * calls)
    return True


def _backoff(config: dict[str, Any], retry_after: int = 0) -> None:
    """Truncated exponential backoff with jitter: 1, 2, 4 … minutes, at most an hour."""
    failures = int(config.get("failures") or 0) + 1
    config["failures"] = failures
    wait = min(3600, 60 * 2 ** (failures - 1)) + random.randint(0, 30)
    config["next_run_at"] = _iso(now() + timedelta(seconds=max(wait, retry_after)))


async def poll_sheet(db: AsyncSession, plugin: PluginConnection) -> int:
    """One read of one sheet. Returns how many leads it handed to the pipeline."""
    from janus_api.sources.ingest import store_event

    config = dict(plugin.config or {})
    config.pop("lease_until", None)
    if config.get("setup") != "ready":
        config.pop("next_run_at", None)
        plugin.config = config
        return 0
    source = await _source(db, plugin)
    if source is None or source.status != "connected":
        config.pop("next_run_at", None)
        plugin.config = config
        return 0
    spreadsheet_id = str(config["spreadsheet_id"])
    header_row = int(config.get("header_row") or 1)
    cursor = int(config.get("cursor") or header_row)
    start = max(header_row + 1, cursor - gs.LOOKBACK + 1)
    try:
        plugin.config = config
        token = await _fresh_google_token(plugin)
        config = dict(plugin.config or {})
        config.pop("lease_until", None)
        header, window_rows = await gs.read(
            token,
            spreadsheet_id,
            [
                gs.a1(str(config["tab"]), header_row, header_row),
                gs.a1(str(config["tab"]), start, start + gs.PAGE + gs.LOOKBACK - 1),
            ],
        )
    except gs.GoogleError as error:
        config = dict(plugin.config or {})
        config.pop("lease_until", None)
        if error.kind == "bad_range":
            # The tab was renamed: find it again by its id.
            try:
                meta = await gs.spreadsheet(_access(plugin) or "", spreadsheet_id)
                tab = next(
                    (t for t in meta["tabs"] if t["sheetId"] == config.get("sheet_id")), None
                )
            except gs.GoogleError:
                tab = None
            if tab is not None:
                config["tab"] = tab["title"]
                config["next_run_at"] = _iso(now() + timedelta(seconds=5))
                plugin.config = config
                return 0
        words = _google_words(error, plugin)
        if error.kind == "auth":
            config.pop("next_run_at", None)
        elif error.kind in ("rate_limited", "unavailable"):
            _backoff(config, error.retry_after)
        else:
            config["next_run_at"] = _iso(now() + timedelta(hours=1))
        plugin.config = config
        if error.kind in ("rate_limited", "unavailable") and int(config["failures"]) < 4:
            return 0  # a short wait is not worth an alarm
        _attention(plugin, words)
        plugin.last_error, plugin.last_error_at = words[:300], now()
        return 0
    headers = header[0] if header else []
    positions = gs.resolve(headers, list(config.get("columns") or []))
    if "phone" not in positions and "email" not in positions:
        config["next_run_at"] = _iso(now() + timedelta(minutes=15))
        plugin.config = config
        words = (
            f"The phone and email columns are not in row {header_row} of "
            f"{config.get('tab')} any more. Check the columns in Plugins."
        )
        _attention(plugin, words)
        plugin.last_error, plugin.last_error_at = words, now()
        return 0
    window = {start + i: row for i, row in enumerate(window_rows)}
    stamp = gs.timestamp_column(headers)
    plan = gs.plan_rows(
        window,
        start,
        list(config.get("seen") or []),
        positions,
        stamp,
        top=start == header_row + 1,
    )
    made = 0
    for number in plan.new_rows:
        payload = gs.shape(window[number], headers, positions, config, number)
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
        receipt = await store_event(
            db,
            source,
            payload,
            body,
            gs.receipt_key(config, plan.fps[number]),
            strict_payload=False,
        )
        made += 0 if receipt.duplicate else 1
    more = plan.more or len(window_rows) >= gs.PAGE + gs.LOOKBACK
    config.update(
        cursor=plan.cursor,
        seen=plan.seen,
        failures=0,
        last_poll_at=_iso(now()),
        last_poll_rows=made,
        next_run_at=_iso(now() + timedelta(seconds=gs.CATCH_UP_EVERY if more else gs.POLL_EVERY)),
    )
    plugin.config = config
    _attention(plugin, None)
    plugin.health_checked_at = now()
    return made


async def refresh_typeform(db: AsyncSession, plugin: PluginConnection) -> None:
    config = dict(plugin.config or {})
    config.pop("lease_until", None)
    plugin.config = config
    refresh_token = unseal_secret(plugin.refresh_token_encrypted)
    if not refresh_token:
        config.pop("next_run_at", None)
        plugin.config = config
        return
    try:
        _typeform_tokens(plugin, await tf.refresh(refresh_token))
        config = dict(plugin.config or {})
        config["failures"] = 0
        plugin.config = config
    except tf.TypeformError as error:
        config = dict(plugin.config or {})
        if error.kind == "auth":
            config.pop("next_run_at", None)
            plugin.config = config
            _attention(plugin, TYPEFORM_WORDS["auth"])
            plugin.last_error, plugin.last_error_at = TYPEFORM_WORDS["auth"], now()
        else:
            _backoff(config)
            plugin.config = config


async def run_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Claims one due connection (a sheet to read, a Typeform sign-in to renew) and does it."""
    if not _google_budget(0):
        return False
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_forms_family_job()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        plugin = await db.get(PluginConnection, claim.id)
        if plugin is None:
            return True
        try:
            async with db.begin_nested():
                if plugin.plugin in GOOGLE:
                    if not _google_budget():
                        config = dict(plugin.config or {})
                        config.pop("lease_until", None)
                        config["next_run_at"] = _iso(now() + timedelta(seconds=30))
                        plugin.config = config
                    else:
                        await poll_sheet(db, plugin)
                else:
                    await refresh_typeform(db, plugin)
                plugin.updated_at = now()
                await db.flush()
        except Exception as error:
            # Never a tight loop: whatever went wrong, the next try is ten minutes away.
            await db.refresh(plugin)
            config = dict(plugin.config or {})
            config.pop("lease_until", None)
            config["next_run_at"] = _iso(now() + timedelta(minutes=10))
            plugin.config = config
            log.warning(
                json.dumps(
                    {
                        "event": "plugin_poll_failed",
                        "connection_id": plugin.id,
                        "plugin": plugin.plugin,
                        "exception_type": type(error).__name__,
                    }
                )
            )
        return True
