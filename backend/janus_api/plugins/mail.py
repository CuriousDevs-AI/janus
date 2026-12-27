"""Email inboxes in Chats, four ways (one plugin, "email_inbox", whose number row says which):

  forwarding  forwarding address in, the mailbox's SMTP out (whatsapp/ingest.receive_email)
  imap_smtp   IMAP pull in (Zoho Mail, cPanel, Gmail / Outlook.com app password), SMTP out
  microsoft   Microsoft 365 / Outlook sign-in: Graph delta in, Graph sendMail out
  gmail       Gmail sign-in (behind Google's approval): history polling in, Gmail send out

The number row's provider is always "email"; provider_config["email_provider"] holds the way.

Whatever way it comes in, a mail is parsed from its raw MIME and filed by store_email exactly as
forwarded mail is (one chat per customer per mailbox, a lead with an owner, attachments saved),
and replies go out through the same account.
"""

import asyncio
import hashlib
from datetime import timedelta

from cryptography.fernet import InvalidToken
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.org.service import lock_workspace
from janus_api.plugins import pulls
from janus_api.plugins.models import PluginConnection
from janus_api.plugins.providers import gmail, mail_imap, mail_oauth, microsoft
from janus_api.plugins.pulls import PullState
from janus_api.sources.models import SourceConnection
from janus_api.whatsapp import providers
from janus_api.whatsapp.models import WhatsAppConnection
from janus_api.whatsapp.providers import email as email_provider
from janus_api.whatsapp.schemas import ConnectionOut

# The way an inbox is connected → the worker's pull for it.
PULL_KINDS = {"imap_smtp": "imap", "microsoft": "microsoft", "gmail": "gmail"}
MAIL_BATCH = 20


# ── Schemas ───────────────────────────────────────────────────────────────────────────────────


class ImapMailboxInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(default="", max_length=80, pattern=r"^[^\x00]*$")
    address: EmailStr
    fromName: str = Field(default="", max_length=120, pattern=r"^[^\x00\r\n]*$")
    imapHost: str = Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9.-]+$")
    imapUsername: str = Field(default="", max_length=254, pattern=r"^[^\x00\r\n]*$")
    folder: str = Field(default="INBOX", min_length=1, max_length=100, pattern=r"^[^\x00\r\n]+$")
    smtpHost: str = Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9.-]+$")
    smtpPort: int = 587
    smtpSecurity: str = Field(default="starttls", pattern="^(starttls|ssl)$")
    smtpUsername: str = Field(default="", max_length=254, pattern=r"^[^\x00\r\n]*$")
    password: SecretStr = Field(min_length=1, max_length=1024)
    markRead: bool = False
    backfillDays: int = Field(default=7, ge=0, le=30)


class OAuthFinishInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=4, max_length=4000, pattern=r"^[\x21-\x7e]+$")
    state: str = Field(min_length=10, max_length=1000, pattern=r"^[A-Za-z0-9_.=-]+$")


class EmailWay(BaseModel):
    provider: str
    name: str
    available: bool
    reason: str | None = None


class OAuthStartOut(BaseModel):
    url: str
    redirectUri: str


class MailStatusOut(BaseModel):
    provider: str
    providerLabel: str
    address: str
    reads: str
    lastSyncAt: str | None
    nextSyncAt: str | None
    failures: int
    problem: str | None
    markRead: bool


# ── What this server offers ─────────────────────────────────────────────────────────────────


def ways() -> list[EmailWay]:
    ms, google = microsoft.configured(), gmail.configured()
    return [
        EmailWay(provider="forwarding", name="Forward to Janus + your SMTP", available=True),
        EmailWay(provider="imap", name="IMAP + SMTP (Zoho, cPanel, app passwords)", available=True),
        EmailWay(
            provider="microsoft", name="Microsoft 365 / Outlook", available=ms is None, reason=ms
        ),
        EmailWay(
            provider="gmail",
            name="Gmail / Google Workspace",
            available=google is None,
            reason=google,
        ),
    ]


# ── IMAP ──────────────────────────────────────────────────────────────────────────────────────


async def connect_imap(
    db: AsyncSession, actor: Actor, data: ImapMailboxInput, ip: str
) -> ConnectionOut:
    from janus_api.plugins.service import check_number
    from janus_api.whatsapp.service import connection_out, save_mailbox

    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    address = str(data.address).lower()
    await check_number(db, actor, f"email:{address}")
    password = data.password.get_secret_value()
    imap_user = data.imapUsername.strip() or address
    host = data.imapHost.strip().lower()
    await asyncio.to_thread(mail_imap.check, host, imap_user, password, data.folder)
    config = {
        "from_address": address,
        "from_name": data.fromName.strip(),
        "smtp_host": data.smtpHost.strip().lower(),
        "smtp_port": str(data.smtpPort),
        "smtp_security": data.smtpSecurity,
        "smtp_username": data.smtpUsername.strip() or address,
        "imap_host": host,
        "imap_username": imap_user,
        "imap_folder": data.folder,
        "mark_read": "yes" if data.markRead else "no",
        "email_provider": "imap_smtp",
    }
    account = providers.Account(
        provider="email",
        phone_id=f"email:{address}",
        waba_id="",
        secret=password,
        webhook_secret="",
        config=config,
    )
    await providers.get("email").health(account)  # the SMTP login, for replies
    row, _ = await save_mailbox(
        db,
        actor,
        address=address,
        provider="email",
        config=config,
        secret=password,
        label=data.label,
        ip=ip,
    )
    await _restart_pull(db, row, "imap", {"backfill_days": data.backfillDays})
    return await connection_out(db, row)


async def _restart_pull(
    db: AsyncSession, row: WhatsAppConnection, kind: str, cursor: dict[str, object]
) -> None:
    assert row.plugin_connection_id is not None
    await pulls.unschedule(db, row.tenant_id, row.plugin_connection_id)
    await pulls.schedule(db, row.tenant_id, row.plugin_connection_id, kind, cursor)


# ── Microsoft 365 and Gmail sign-in ───────────────────────────────────────────────────────────


def _module(provider: str):  # type: ignore[no-untyped-def]
    if provider == "microsoft":
        return microsoft
    if provider == "gmail":
        return gmail
    raise ApiError("unknown_provider", "Sign in with Microsoft or Google.", 404)


def oauth_start(actor: Actor, provider: str) -> OAuthStartOut:
    module = _module(provider)
    reason = module.configured()
    if reason:
        raise ApiError("plugin_unavailable", reason, 422)
    state = mail_oauth.make_state(actor.session.tenant_id, actor.user.id, provider)
    return OAuthStartOut(
        url=module.authorize_url(state), redirectUri=mail_oauth.redirect_uri(provider)
    )


async def oauth_finish(
    db: AsyncSession, actor: Actor, provider: str, data: OAuthFinishInput, ip: str
) -> ConnectionOut:
    from janus_api.plugins.service import check_number
    from janus_api.whatsapp.service import connection_out, save_mailbox

    module = _module(provider)
    reason = module.configured()
    if reason:
        raise ApiError("plugin_unavailable", reason, 422)
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "sources:manage")
    mail_oauth.read_state(data.state, tenant_id, actor.user.id, provider)
    tokens = await module.exchange(data.code, data.state)
    if not tokens.refresh_token:
        raise ApiError("oauth_failed", "The sign-in gave Janus no lasting access. Try again.", 422)
    if provider == "microsoft":
        address, name = await microsoft.me(tokens.access_token)
    else:
        address, _ = await gmail.profile(tokens.access_token)
        name = ""
    if "@" not in address:
        raise ApiError("oauth_failed", "The sign-in did not say which mailbox it is.", 422)
    await check_number(db, actor, f"email:{address}")
    config = {"from_address": address, "from_name": name[:120], "email_provider": provider}
    row, _ = await save_mailbox(
        db,
        actor,
        address=address,
        provider="email",
        config=config,
        secret=tokens.refresh_token,
        label=name or address,
        ip=ip,
    )
    plugin = await db.get(PluginConnection, row.plugin_connection_id)
    assert plugin is not None
    encrypt = cipher().encrypt
    plugin.refresh_token_encrypted = encrypt(tokens.refresh_token.encode()).decode()
    plugin.credentials_encrypted = encrypt(tokens.access_token.encode()).decode()
    plugin.token_expires_at = now() + microsoft.sign_in_lasts() if provider == "microsoft" else None
    plugin.config = {
        **(plugin.config or {}),
        "email_provider": provider,
        "access_expires_at": int((now() + timedelta(seconds=tokens.expires_in)).timestamp()),
    }
    plugin.status, plugin.last_error = "connected", None
    await _restart_pull(db, row, provider, {"backfill_days": 7})
    return await connection_out(db, row)


async def forget_sign_in(db: AsyncSession, plugin: PluginConnection) -> None:
    """On disconnect: polling stops, Google's grant is revoked, the tokens are forgotten.
    (Microsoft has no per-app revoke; the admin can remove Janus at myapps.microsoft.com.)"""
    await pulls.unschedule(db, plugin.tenant_id, plugin.id)
    if plugin.refresh_token_encrypted and (plugin.config or {}).get("email_provider") == "gmail":
        try:
            await gmail.revoke(cipher().decrypt(plugin.refresh_token_encrypted.encode()).decode())
        except InvalidToken:
            pass
    if plugin.plugin == "email_inbox":
        plugin.refresh_token_encrypted = None
        plugin.credentials_encrypted = None
        plugin.token_expires_at = None


async def status(db: AsyncSession, actor: Actor, connection_id: int) -> MailStatusOut:
    from janus_api.plugins.service import get_plugin

    plugin = await get_plugin(db, actor, connection_id)
    row = await _number(db, plugin)
    if row is None:
        raise ApiError("not_found", "This account is not an inbox.", 404)
    state = await pulls.state_for(db, plugin.tenant_id, plugin.id)
    kind = row.provider_config.get("email_provider") or "forwarding"
    reads, label = {
        "forwarding": ("Forwarded mail, as soon as it arrives", "Forwarding + your SMTP"),
        "imap_smtp": (
            f"IMAP from {row.provider_config.get('imap_host', '')}, every 2 minutes",
            "IMAP + SMTP",
        ),
        "microsoft": ("The Microsoft 365 inbox, every 2 minutes", "Microsoft 365 / Outlook"),
        "gmail": ("The Gmail inbox, every 2 minutes", "Gmail"),
    }.get(kind, ("", kind))
    return MailStatusOut(
        provider=kind,
        providerLabel=label,
        address=row.provider_config.get("from_address", ""),
        reads=reads,
        lastSyncAt=state.last_ok_at.isoformat() if state and state.last_ok_at else None,
        nextSyncAt=state.next_at.isoformat() if state else None,
        failures=state.failures if state else 0,
        problem=plugin.last_error if state and state.failures else None,
        markRead=row.provider_config.get("mark_read") == "yes",
    )


# ── The worker's pulls ────────────────────────────────────────────────────────────────────────


async def _number(db: AsyncSession, plugin: PluginConnection) -> WhatsAppConnection | None:
    row: WhatsAppConnection | None = await db.scalar(
        select(WhatsAppConnection).where(
            WhatsAppConnection.tenant_id == plugin.tenant_id,
            WhatsAppConnection.plugin_connection_id == plugin.id,
        )
    )
    return row


async def _mailbox(
    db: AsyncSession, plugin: PluginConnection
) -> tuple[WhatsAppConnection, SourceConnection]:
    row = await _number(db, plugin)
    source = await db.get(SourceConnection, row.connection_id) if row else None
    if row is None or source is None or source.status != "connected":
        raise ApiError("not_connected", "The inbox is disconnected.", 422)
    return row, source


def _parse(raw: bytes) -> email_provider.ParsedEmail | None:
    try:
        parsed = email_provider.parse_mime(raw)
    except Exception:  # a broken message is skipped, never a stuck mailbox
        return None
    if "@" not in parsed.sender:
        return None
    if not parsed.message_id:
        parsed.message_id = f"<janus-{hashlib.sha256(raw).hexdigest()[:32]}@pulled>"
    return parsed


async def file_raw(
    db: AsyncSession, source: SourceConnection, row: WhatsAppConnection, raws: list[bytes]
) -> int:
    """Files pulled messages like forwarded ones; attachments are saved first, as there."""
    from janus_api.whatsapp.ingest import store_email

    filed = 0
    for raw in raws:
        parsed = _parse(raw)
        if parsed is None:
            continue
        if await store_email(db, source, row, parsed):
            filed += 1
    return filed


async def pull_imap(db: AsyncSession, state: PullState, plugin: PluginConnection) -> bool:
    row, source = await _mailbox(db, plugin)
    config = row.provider_config
    password = providers.account_for(row).secret
    cursor = {k: int(v) for k, v in (state.cursor or {}).items() if isinstance(v, int)}
    batch = await asyncio.to_thread(
        mail_imap.fetch,
        config.get("imap_host", ""),
        config.get("imap_username", ""),
        password,
        cursor,
        folder=config.get("imap_folder", "INBOX"),
        mark_read=config.get("mark_read") == "yes",
        backfill_days=int(cursor.get("backfill_days", mail_imap.BACKFILL_DAYS)),
    )
    await file_raw(db, source, row, batch.messages)
    state.cursor = {**batch.cursor, "backfill_days": int(cursor.get("backfill_days", 7))}
    return batch.more


# Access-token expiry per account, for this worker process: plugin config is not the worker's
# to write, so a restart only costs one refresh.
plugin_cache: dict[int, int] = {}


async def _token(db: AsyncSession, plugin: PluginConnection, row: WhatsAppConnection) -> str:
    """A fresh access token: the stored one while it has five minutes left, else a refresh."""
    expires = plugin_cache.get(plugin.id) or int(
        (plugin.config or {}).get("access_expires_at") or 0
    )
    if plugin.credentials_encrypted and expires > now().timestamp() + 300:
        try:
            return cipher().decrypt(plugin.credentials_encrypted.encode()).decode()
        except InvalidToken:
            pass
    return await _access_force(db, plugin, row)


async def _access_force(db: AsyncSession, plugin: PluginConnection, row: WhatsAppConnection) -> str:
    """Refreshes the sign-in, keeping a rotated refresh token (Microsoft rotates them)."""
    kind = PULL_KINDS[row.provider_config.get("email_provider") or ""]
    decrypt = cipher().decrypt
    refresh_token = (
        decrypt(plugin.refresh_token_encrypted.encode()).decode()
        if plugin.refresh_token_encrypted
        else providers.account_for(row).secret
    )
    module = microsoft if kind == "microsoft" else gmail
    tokens: mail_oauth.Tokens = await module.refresh(refresh_token)
    encrypt = cipher().encrypt
    plugin.credentials_encrypted = encrypt(tokens.access_token.encode()).decode()
    if tokens.refresh_token and tokens.refresh_token != refresh_token:
        sealed = encrypt(tokens.refresh_token.encode()).decode()
        plugin.refresh_token_encrypted = sealed
        row.access_token_encrypted = sealed
    if kind == "microsoft":
        plugin.token_expires_at = now() + microsoft.sign_in_lasts()
    plugin_cache[plugin.id] = int((now() + timedelta(seconds=tokens.expires_in)).timestamp())
    return tokens.access_token


async def pull_microsoft(db: AsyncSession, state: PullState, plugin: PluginConnection) -> bool:
    row, source = await _mailbox(db, plugin)
    access = await _token(db, plugin, row)
    cursor = dict(state.cursor or {})
    days = int(cursor.get("backfill_days", 7) or 0)
    link = str(cursor.get("link") or microsoft.first_link(now() - timedelta(days=max(days, 0))))
    raws: list[bytes] = []
    done = True
    for _ in range(4):
        try:
            ids, link, done = await microsoft.delta(access, link)
        except microsoft.ResyncNeeded:
            link, done = microsoft.first_link(now() - timedelta(days=2)), False
            break
        for message_id in ids[:MAIL_BATCH]:
            content = await microsoft.mime(access, message_id)
            if content:
                raws.append(content)
        if done or len(raws) >= MAIL_BATCH:
            break
    await file_raw(db, source, row, raws)
    state.cursor = {"link": link, "backfill_days": days}
    return not done


async def pull_gmail(db: AsyncSession, state: PullState, plugin: PluginConnection) -> bool:
    row, source = await _mailbox(db, plugin)
    access = await _token(db, plugin, row)
    cursor = dict(state.cursor or {})
    days = int(cursor.get("backfill_days", 7) or 0)
    start = str(cursor.get("history") or "")
    page = cursor.get("page")
    more = False
    if not start:
        _, start = await gmail.profile(access)
        ids = await gmail.recent(access, max(days, 1)) if days else []
        latest = start
    else:
        try:
            ids, next_page, latest = await gmail.history(access, start, str(page) if page else None)
        except gmail.ResyncNeeded:
            state.cursor = {"backfill_days": 2}
            return True
        more = bool(next_page)
        page = next_page
    raws = []
    for message_id in ids[:MAIL_BATCH]:
        content = await gmail.raw(access, message_id)
        if content:
            raws.append(content)
    await file_raw(db, source, row, raws)
    state.cursor = {
        "history": start if more else latest,
        "backfill_days": days,
        **({"page": page} if more and page else {}),
    }
    return more
