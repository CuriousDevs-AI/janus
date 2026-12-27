"""Telephony settings per account, and call records pulled where the provider has an API.

Lead setting (all providers): which calls make a lead for a new number — incoming (default),
missed only, or all (outgoing too). Kept on the account and copied onto each call as it arrives.

Pulled call records, as a fallback for webhooks that were missed or never set up:
- Exotel: bulk Call Details, GET https://<subdomain>/v1/Accounts/<sid>/Calls.json with HTTP Basic
  (API key, API token), DateCreated "gte:…;lte:…", PageSize ≤ 100, SortBy DateCreated:asc;
  pages through Metadata.NextPageUri. Only final calls (completed, failed, busy, no-answer).
  https://developer.exotel.com/docs/voice-v1/api-reference/call-details
  Rate limit 100 requests per minute (https://docs.exotel.com/voice-apis/rate-limits): one page
  per few seconds at most here, every ten minutes.
- Tata Smartflo: GET https://api-smartflo.tatateleservices.com/v1/call/records with an API token
  made in the portal (API Connect → API Tokens; they expire after 1–90 days),
  from_date / to_date ("Y-m-d H:i:s"), page, limit.
  https://docs.smartflo.tatatelebusiness.com/reference/v1callrecords
A pulled call has the same provider call id as its webhook, so it is filed once either way.
MyOperator, Knowlarity and Ozonetel: webhook only here (their pull APIs are not documented well
enough to build on).
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import InvalidToken
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.models import DetailValue
from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.org.service import lock_workspace
from janus_api.plugins import pulls
from janus_api.plugins.models import PluginConnection
from janus_api.plugins.providers import mail_oauth
from janus_api.plugins.pulls import PullState
from janus_api.sources.models import SourceConnection

IST = timezone(timedelta(hours=5, minutes=30))
EXOTEL_HOSTS = {"api.exotel.com", "api.in.exotel.com"}
SMARTFLO = "https://api-smartflo.tatateleservices.com"
FINAL = {"completed", "failed", "busy", "no-answer"}
PAGES = 3
LOOKBACK = timedelta(hours=3)
CALL_PLUGINS = {"exotel", "myoperator", "tata_tele", "knowlarity", "ozonetel"}
PULLS = {"exotel": "exotel", "tata_tele": "smartflo"}


class ExotelKeys(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apiKey: str = Field(min_length=4, max_length=200, pattern=r"^[A-Za-z0-9_-]+$")
    apiToken: SecretStr = Field(min_length=4, max_length=200)
    accountSid: str = Field(min_length=2, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")
    subdomain: str = "api.exotel.com"


class SmartfloKeys(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apiToken: SecretStr = Field(min_length=10, max_length=4000)


class CallSettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leadMode: str | None = Field(default=None, pattern="^(incoming|missed|all)$")
    exotel: ExotelKeys | None = None
    smartflo: SmartfloKeys | None = None
    removeApi: bool = False


class CallSettingsOut(BaseModel):
    leadMode: str
    apiSupported: bool
    apiConnected: bool
    apiDetail: str | None
    lastPullAt: str | None
    pullProblem: str | None


def _exotel_base(subdomain: str, sid: str) -> str:
    host = subdomain.strip().lower().removeprefix("https://").strip("/")
    if host not in EXOTEL_HOSTS:
        raise ApiError(
            "api_host_invalid",
            "Use api.exotel.com (Singapore accounts) or api.in.exotel.com (Mumbai accounts).",
            422,
        )
    return f"https://{host}/v1/Accounts/{sid}"


async def _exotel_page(
    base: str, key: str, token: str, url: str | None, since: str, until: str
) -> tuple[list[dict[str, Any]], str | None]:
    async with mail_oauth.client() as http:
        try:
            if url:
                parts = urlsplit(url)
                if parts.netloc or not parts.path.startswith("/v1/Accounts/"):
                    raise ApiError("provider_error", "Exotel gave an unexpected page link.", 502)
                origin = urlsplit(base)
                response = await http.get(
                    f"{origin.scheme}://{origin.netloc}{url}", auth=(key, token)
                )
            else:
                response = await http.get(
                    f"{base}/Calls.json",
                    params={
                        "DateCreated": f"gte:{since};lte:{until}",
                        "PageSize": 100,
                        "SortBy": "DateCreated:asc",
                    },
                    auth=(key, token),
                )
        except httpx.HTTPError as error:
            raise ApiError("provider_unreachable", "Exotel did not answer.", 502) from error
    if response.status_code in (401, 403):
        raise ApiError("provider_auth_failed", "Exotel refused the API key or token.", 422)
    if response.status_code == 429:
        raise mail_oauth.RetryLater(mail_oauth.retry_after(response))
    if response.status_code != 200:
        raise ApiError("provider_error", f"Exotel answered {response.status_code}.", 502)
    body = response.json()
    calls = body.get("Calls") or []
    meta = body.get("Metadata") or {}
    return [c for c in calls if isinstance(c, dict)], meta.get("NextPageUri") or None


async def _smartflo_page(
    token: str, page: int, since: str, until: str
) -> tuple[list[dict[str, Any]], bool]:
    async with mail_oauth.client() as http:
        try:
            response = await http.get(
                f"{SMARTFLO}/v1/call/records",
                params={"from_date": since, "to_date": until, "page": page, "limit": 50},
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            )
        except httpx.HTTPError as error:
            raise ApiError("provider_unreachable", "Smartflo did not answer.", 502) from error
    if response.status_code in (401, 403):
        raise ApiError(
            "provider_auth_failed",
            "Smartflo refused the API token (they expire): make a new one in API Connect.",
            422,
        )
    if response.status_code == 429:
        raise mail_oauth.RetryLater(mail_oauth.retry_after(response))
    if response.status_code != 200:
        raise ApiError("provider_error", f"Smartflo answered {response.status_code}.", 502)
    body = response.json()
    results = [r for r in body.get("results") or [] if isinstance(r, dict)]
    count = int(body.get("count") or 0)
    return results, page * 50 < count


def _stamp(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")


def _keys(plugin: PluginConnection) -> dict[str, str]:
    if not plugin.credentials_encrypted:
        raise ApiError("provider_auth_failed", "Add the provider's API keys again.", 422)
    try:
        return dict(json.loads(cipher().decrypt(plugin.credentials_encrypted.encode())))
    except (InvalidToken, ValueError) as error:
        raise ApiError("provider_auth_failed", "Add the provider's API keys again.", 422) from error


async def _source(db: AsyncSession, plugin: PluginConnection) -> SourceConnection:
    source = await db.scalar(
        select(SourceConnection).where(
            SourceConnection.tenant_id == plugin.tenant_id,
            SourceConnection.plugin_connection_id == plugin.id,
            SourceConnection.kind == "webhook",
        )
    )
    if source is None or source.status != "connected":
        raise ApiError("not_connected", "The account is disconnected.", 422)
    return source


async def pull_exotel(db: AsyncSession, state: PullState, plugin: PluginConnection) -> bool:
    from janus_api.sources.ingest import accept_call

    source = await _source(db, plugin)
    keys = _keys(plugin)
    config = plugin.config or {}
    base = _exotel_base(str(config.get("exotel_subdomain", "")), str(config.get("exotel_sid", "")))
    cursor = dict(state.cursor or {})
    moment = now()
    since = str(cursor.get("since") or _stamp(moment - timedelta(days=1)))
    until = _stamp(moment - timedelta(minutes=2))
    url = cursor.get("next")
    more = False
    for _ in range(PAGES):
        calls, url = await _exotel_page(
            base, keys["api_key"], keys["api_token"], str(url) if url else None, since, until
        )
        for call in calls:
            if str(call.get("Status")) in FINAL:
                await accept_call(db, source, dict(call))
        if not url:
            break
    else:
        more = bool(url)
    # The next window looks back three hours: a call is listed by when it started and is final
    # only when it ends, so a long call is read once it is over. Repeats are recognised by
    # their CallSid and filed once.
    state.cursor = {"since": since, "next": url} if more else {"since": _stamp(moment - LOOKBACK)}
    return more


async def pull_smartflo(db: AsyncSession, state: PullState, plugin: PluginConnection) -> bool:
    from janus_api.sources.ingest import accept_call

    source = await _source(db, plugin)
    token = _keys(plugin)["api_token"]
    cursor = dict(state.cursor or {})
    moment = now()
    since = str(cursor.get("since") or _stamp(moment - timedelta(days=1)))
    until = str(cursor.get("until") or _stamp(moment - timedelta(minutes=2)))
    page = int(cursor.get("page") or 1)
    more = False
    for _ in range(PAGES):
        results, more = await _smartflo_page(token, page, since, until)
        for call in results:
            if not call.get("direction"):
                continue
            await accept_call(db, source, dict(call))
        if not more:
            break
        page += 1
    state.cursor = (
        {"since": since, "until": until, "page": page + 1}
        if more
        else {"since": _stamp(moment - LOOKBACK)}
    )
    return more


# ── Settings (the panel) ──────────────────────────────────────────────────────────────────────


async def settings_out(db: AsyncSession, actor: Actor, connection_id: int) -> CallSettingsOut:
    from janus_api.plugins.service import get_plugin

    plugin = await get_plugin(db, actor, connection_id)
    if plugin.plugin not in CALL_PLUGINS:
        raise ApiError("not_telephony", "This account is not a telephony account.", 422)
    state = await pulls.state_for(db, plugin.tenant_id, plugin.id)
    config = plugin.config or {}
    detail = None
    if plugin.plugin == "exotel" and config.get("exotel_sid"):
        detail = f"Account {config['exotel_sid']} on {config.get('exotel_subdomain')}"
    elif plugin.plugin == "tata_tele" and plugin.credentials_encrypted:
        detail = "Smartflo API token saved"
    return CallSettingsOut(
        leadMode=str(config.get("lead_mode") or "incoming"),
        apiSupported=plugin.plugin in PULLS,
        apiConnected=state is not None,
        apiDetail=detail,
        lastPullAt=state.last_ok_at.isoformat() if state and state.last_ok_at else None,
        pullProblem=plugin.last_error if state and state.failures else None,
    )


async def update_settings(
    db: AsyncSession, actor: Actor, connection_id: int, data: CallSettingsInput, ip: str
) -> CallSettingsOut:
    from janus_api.plugins.service import get_plugin

    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    plugin = await get_plugin(db, actor, connection_id, change=True)
    if plugin.plugin not in CALL_PLUGINS:
        raise ApiError("not_telephony", "This account is not a telephony account.", 422)
    config = dict(plugin.config or {})
    changes: dict[str, DetailValue] = {}
    if data.leadMode:
        config["lead_mode"] = data.leadMode
        changes["lead_mode"] = data.leadMode
    if data.removeApi:
        plugin.credentials_encrypted = None
        for key in ("exotel_sid", "exotel_subdomain"):
            config.pop(key, None)
        await pulls.unschedule(db, tenant_id, plugin.id)
        changes["api"] = "removed"
    elif data.exotel is not None:
        if plugin.plugin != "exotel":
            raise ApiError("invalid_keys", "These are Exotel keys.", 422)
        base = _exotel_base(data.exotel.subdomain, data.exotel.accountSid)
        token = data.exotel.apiToken.get_secret_value()
        moment = now()
        await _exotel_page(
            base,
            data.exotel.apiKey,
            token,
            None,
            _stamp(moment - timedelta(hours=1)),
            _stamp(moment),
        )
        plugin.credentials_encrypted = (
            cipher()
            .encrypt(json.dumps({"api_key": data.exotel.apiKey, "api_token": token}).encode())
            .decode()
        )
        config["exotel_sid"] = data.exotel.accountSid
        config["exotel_subdomain"] = urlsplit(base).netloc
        await pulls.schedule(db, tenant_id, plugin.id, "exotel", {})
        changes["api"] = "exotel"
    elif data.smartflo is not None:
        if plugin.plugin != "tata_tele":
            raise ApiError("invalid_keys", "This is a Smartflo token.", 422)
        token = data.smartflo.apiToken.get_secret_value()
        moment = now()
        await _smartflo_page(token, 1, _stamp(moment - timedelta(hours=1)), _stamp(moment))
        plugin.credentials_encrypted = (
            cipher().encrypt(json.dumps({"api_token": token}).encode()).decode()
        )
        await pulls.schedule(db, tenant_id, plugin.id, "smartflo", {})
        changes["api"] = "smartflo"
    plugin.config = config
    plugin.updated_at = now()
    record(
        db,
        "plugin.call_settings_updated",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"connection_id": plugin.id, **changes},
    )
    await db.flush()
    return await settings_out(db, actor, plugin.id)
