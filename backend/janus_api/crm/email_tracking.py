"""Email open and click tracking for emails Janus sends to customers (migration 0330).

Every customer email leaves through the chat outbox (a reply in Chats, a sequence step, a
workflow's Send an email step, a quote sent by email) and the send worker hands it to the
mailbox's provider (SMTP, IMAP + SMTP, Microsoft 365 or Gmail). Just before that, `prepare`:

1. decides whether this email is tracked: the company's switch for its category (sales emails on,
   transactional off, by default), the customer's own opt-out, and never an email to someone in
   the company itself;
2. writes the tracking row and one row per link, and adds an HTML version of the email in which
   each link points to Janus's redirect (`/e/c/{token}`) and a 1x1 transparent image
   (`/e/o/{token}`) sits at the end. The plain-text version stays exactly as written.

Tokens are signed with the server's secret (HMAC-SHA256): they carry only the company's and the
row's numbers, never an address or a name, and a changed token is refused. A click goes only to
the address stored with the row (http or https), never to one taken from the request, so the
redirect cannot be used to send people anywhere else. After the company's expiry (90 days by
default) nothing more is recorded; a click on an old link still reaches the stored address.

Opens are not proof of reading. Apple Mail Privacy Protection loads every image when the email
arrives, Gmail and Yahoo load images through their own proxies, and security scanners open emails
and follow links within seconds of delivery. Each open and click is classed by its browser string
and timing (`classify`); one that may have been a machine counts as "opened (may be automatic)",
and only a likely person's open or click notifies the owner.

The public endpoints answer at once (the image, or the redirect) and record the hit afterwards
in a background task, under the company's row security; each address and each token is limited.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    and_,
    func,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Mapped, mapped_column

from janus_api.core.config import get_settings
from janus_api.core.db import Base, session_factory
from janus_api.core.security import now
from janus_api.core.tenancy import set_context

log = logging.getLogger(__name__)

Source = Literal["manual", "sequence", "workflow", "quote", "automation"]
Category = Literal["sales", "transactional"]
SETTINGS_CATEGORY = "email_tracking"
DEFAULT_SETTINGS: dict[str, Any] = {"sales": True, "transactional": False, "expiresDays": 90}
EXPIRY_CHOICES = (30, 60, 90, 180, 365)
MAX_LINKS = 20
SOURCE_LABELS: dict[str, str] = {
    "manual": "Sent from Chats",
    "sequence": "Sequence",
    "workflow": "Workflow",
    "quote": "Quote",
    "automation": "Chat automation",
}
# The 1x1 transparent GIF the pixel answers with.
GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


class EmailTracking(Base):
    __tablename__ = "crm_email_tracking"
    tenant_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tenants.id"))
    message_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("whatsapp_messages.id"))
    conversation_id: Mapped[int | None] = mapped_column(BigInteger)
    contact_id: Mapped[int | None] = mapped_column(BigInteger)
    lead_id: Mapped[int | None] = mapped_column(BigInteger)
    deal_id: Mapped[int | None] = mapped_column(BigInteger)
    sender_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    notify_user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"))
    source: Mapped[str] = mapped_column(String(20))
    category: Mapped[str] = mapped_column(String(20))
    sequence_id: Mapped[int | None] = mapped_column(BigInteger)
    step_index: Mapped[int | None] = mapped_column(Integer)
    workflow_id: Mapped[int | None] = mapped_column(BigInteger)
    template_id: Mapped[int | None] = mapped_column(BigInteger)
    quote_id: Mapped[int | None] = mapped_column(BigInteger)
    subject: Mapped[str] = mapped_column(String(500), default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    open_count: Mapped[int] = mapped_column(Integer, default=0)
    automatic_open_count: Mapped[int] = mapped_column(Integer, default=0)
    first_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_human_open_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_open_agent: Mapped[str | None] = mapped_column(String(20))
    click_count: Mapped[int] = mapped_column(Integer, default=0)
    automatic_click_count: Mapped[int] = mapped_column(Integer, default=0)
    first_clicked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_clicked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EmailTrackingLink(Base):
    __tablename__ = "crm_email_tracking_links"
    tenant_id: Mapped[int] = mapped_column(BigInteger)
    tracking_id: Mapped[int] = mapped_column(BigInteger)
    position: Mapped[int] = mapped_column(SmallInteger)
    url: Mapped[str] = mapped_column(String(2000))
    label: Mapped[str] = mapped_column(String(200), default="")
    click_count: Mapped[int] = mapped_column(Integer, default=0)
    automatic_click_count: Mapped[int] = mapped_column(Integer, default=0)
    first_clicked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_clicked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ── Tokens ──────────────────────────────────────────────────────────────────────────────────


TOKEN_BODY = re.compile(r"^([oc])(\d{1,18})x(\d{1,18})x(\d{1,2})$")
TOKEN_SHAPE = re.compile(r"^[A-Za-z0-9_.-]{20,80}$")


def _key() -> bytes:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    return hashlib.sha256(b"janus-email-tracking:" + secret).digest()


def _sign(body: str) -> str:
    digest = hmac.new(_key(), body.encode(), hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def make_token(kind: Literal["o", "c"], tenant_id: int, tracking_id: int, position: int = 0) -> str:
    """A signed token: the kind (open or click), the company, the row and the link. Numbers only:
    no address, name or subject is ever in the link."""
    body = f"{kind}{tenant_id}x{tracking_id}x{position}"
    return f"{body}.{_sign(body)}"


def read_token(token: str, kind: Literal["o", "c"]) -> tuple[int, int, int] | None:
    """(company, row, link) from a token whose signature is right, else None."""
    if not TOKEN_SHAPE.fullmatch(token) or token.count(".") != 1:
        return None
    body, signature = token.split(".")
    match = TOKEN_BODY.fullmatch(body)
    if match is None or match[1] != kind:
        return None
    if not hmac.compare_digest(signature, _sign(body)):
        return None
    return int(match[2]), int(match[3]), int(match[4])


def open_url(tenant_id: int, tracking_id: int) -> str:
    base = get_settings().frontend_url.rstrip("/")
    return f"{base}/e/o/{make_token('o', tenant_id, tracking_id)}"


def click_url(tenant_id: int, tracking_id: int, position: int) -> str:
    base = get_settings().frontend_url.rstrip("/")
    return f"{base}/e/c/{make_token('c', tenant_id, tracking_id, position)}"


# ── Who opened it: a person, or maybe a machine ─────────────────────────────────────────────


AgentClass = Literal[
    "apple_mail",
    "gmail_proxy",
    "yahoo_proxy",
    "scanner",
    "prefetch",
    "mail_app",
    "browser",
    "unknown",
]
# Opens a machine may have made: the label says "may be automatic", never "read".
AUTOMATIC: frozenset[str] = frozenset(
    {"apple_mail", "gmail_proxy", "yahoo_proxy", "scanner", "prefetch", "unknown"}
)
SCANNER_WORDS = (
    "bot",
    "crawler",
    "spider",
    "scanner",
    "python",
    "curl",
    "wget",
    "go-http-client",
    "java/",
    "okhttp",
    "libwww",
    "headless",
    "phantomjs",
    "barracuda",
    "mimecast",
    "proofpoint",
    "symantec",
    "trendmicro",
    "trend micro",
    "fortinet",
    "forcepoint",
    "sophos",
    "ironport",
    "safelinks",
    "microsoft url",
    "preview",
    "facebookexternalhit",
    "slackbot",
    "whatsapp",
    "skypeuripreview",
    "axios",
    "node-fetch",
    "httpclient",
    "aiohttp",
    "httpx",
    "postman",
)
APPLE_MAIL = re.compile(
    r"^Mozilla/5\.0 \((Macintosh; Intel Mac OS X|iPhone; CPU iPhone OS|iPad; CPU OS) [\d_]+"
    r"(?: like Mac OS X)?\) AppleWebKit/[\d.]+ \(KHTML, like Gecko\)(?: Mobile/\w+)?$"
)
# A machine that opens or follows links on delivery does it within seconds of the send.
OPEN_PREFETCH_SECONDS = 2
CLICK_PREFETCH_SECONDS = 30
# A scanner follows every link of an email at once; a person does not click two in 2 seconds.
BURST_SECONDS = 2


def classify(
    user_agent: str, seconds_after_send: float, kind: Literal["open", "click"] = "open"
) -> AgentClass:
    """What most likely made this request, from the browser string and the timing alone."""
    agent = (user_agent or "").strip()
    lower = agent.lower()
    if not agent or any(word in lower for word in SCANNER_WORDS):
        return "scanner"
    if "googleimageproxy" in lower or "ggpht.com" in lower:
        return "gmail_proxy"
    if "yahoomailproxy" in lower:
        return "yahoo_proxy"
    limit = CLICK_PREFETCH_SECONDS if kind == "click" else OPEN_PREFETCH_SECONDS
    if seconds_after_send < limit:
        return "prefetch"
    # Apple Mail (and its Privacy Protection proxy, which loads images on its own) sends the bare
    # WebKit string with no browser name, or just "Mozilla/5.0".
    if agent == "Mozilla/5.0" or APPLE_MAIL.fullmatch(agent):
        return "apple_mail" if kind == "open" else "browser"
    if any(
        word in lower
        for word in ("outlook", "microsoft office", "thunderbird", "ms-office", "airmail")
    ):
        return "mail_app"
    if lower.startswith("mozilla/") and any(
        word in lower for word in ("chrome/", "firefox/", "safari/", "edg/", "opr/")
    ):
        return "browser"
    return "unknown"


AGENT_LABELS: dict[str, str] = {
    "apple_mail": "Apple Mail (Privacy Protection may load images on its own)",
    "gmail_proxy": "Gmail's image proxy (may load images on its own)",
    "yahoo_proxy": "Yahoo's image proxy (may load images on its own)",
    "scanner": "A security scanner or link preview",
    "prefetch": "Within seconds of sending (likely the mail server)",
    "mail_app": "A mail app",
    "browser": "A browser",
    "unknown": "An unrecognised client",
}


# ── Settings ────────────────────────────────────────────────────────────────────────────────


def clean_settings(stored: object) -> dict[str, Any]:
    out = dict(DEFAULT_SETTINGS)
    if isinstance(stored, dict):
        for key in ("sales", "transactional"):
            if isinstance(stored.get(key), bool):
                out[key] = stored[key]
        days = stored.get("expiresDays")
        if isinstance(days, int) and not isinstance(days, bool) and days in EXPIRY_CHOICES:
            out["expiresDays"] = days
    return out


async def company_settings(db: AsyncSession, tenant_id: int) -> dict[str, Any]:
    from janus_api.business.models import BusinessSettings

    stored = await db.scalar(
        select(BusinessSettings.settings).where(
            BusinessSettings.tenant_id == tenant_id,
            BusinessSettings.category == SETTINGS_CATEGORY,
        )
    )
    return clean_settings(stored)


# ── The email's HTML, with tracked links and the pixel ──────────────────────────────────────


URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
TRAILING = ".,;:!?)]}'\""
LABEL_BEFORE = re.compile(r"([^\s:–—-][^:–—]{0,58}?)\s*[:–—-]\s*$")


def safe_url(url: str) -> str | None:
    """The address if it is a plain http(s) link Janus may store and redirect to, else None."""
    if len(url) > 2000 or any(ord(ch) < 33 or ord(ch) == 127 for ch in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    if parts.username or parts.password:
        return None
    return url


def _trim(url: str) -> str:
    while url and url[-1] in TRAILING:
        if url[-1] == ")" and url.count("(") >= url.count(")"):
            break
        url = url[:-1]
    return url


def _label(before: str, url: str) -> str:
    """A link after "Price list:" is labelled "Price list"; a bare link by its address."""
    found = LABEL_BEFORE.search(before)
    if found:
        words = found[1].strip()
        sentence = re.split(r"[.!?]\s+", words)[-1].strip()
        if 0 < len(sentence) <= 60:
            return sentence
    parts = urlsplit(url)
    shown = (parts.hostname or "") + (parts.path if parts.path not in ("", "/") else "")
    return shown[:60] + ("…" if len(shown) > 60 else "")


def _untracked(url: str) -> bool:
    """Unsubscribe links go straight to the page: never counted, never through the redirect."""
    return "/unsubscribe/" in url or "/v1/unsubscribe" in url


@dataclass
class Link:
    position: int
    url: str
    label: str


def find_links(text: str) -> list[Link]:
    """The distinct http(s) links in the email's text, in order (at most MAX_LINKS)."""
    out: dict[str, Link] = {}
    for line in text.splitlines():
        for match in URL.finditer(line):
            url = safe_url(_trim(match[0]))
            if url is None or _untracked(url) or url in out:
                continue
            if len(out) >= MAX_LINKS:
                return list(out.values())
            out[url] = Link(len(out) + 1, url, _label(line[: match.start()], url))
    return list(out.values())


def render_html(text: str, links: dict[str, str], pixel: str | None) -> str:
    """The text as simple HTML: escaped, line breaks kept, each link an anchor (through its
    tracked address when it has one) and the pixel at the end."""
    parts: list[str] = []
    for line in text.split("\n"):
        out: list[str] = []
        last = 0
        for match in URL.finditer(line):
            raw = _trim(match[0])
            url = safe_url(raw)
            end = match.start() + len(raw)
            out.append(html.escape(line[last : match.start()]))
            if url is None:
                out.append(html.escape(raw))
            else:
                href = links.get(url, url)
                out.append(f'<a href="{html.escape(href, quote=True)}">{html.escape(raw)}</a>')
            last = end
        out.append(html.escape(line[last:]))
        parts.append("".join(out))
    body = "<br>\n".join(parts)
    image = (
        f'<img src="{html.escape(pixel, quote=True)}" width="1" height="1" alt="" '
        'style="display:block;width:1px;height:1px;border:0;margin:0;padding:0">'
        if pixel
        else ""
    )
    return (
        '<!doctype html><html><head><meta charset="utf-8"></head>'
        '<body style="margin:0;padding:0">'
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5;'
        f'color:#111111">{body}</div>{image}</body></html>'
    )


# ── At send time (the worker) ───────────────────────────────────────────────────────────────


def source_of(payload: dict[str, Any]) -> Source:
    if payload.get("sequence_id"):
        return "sequence"
    if payload.get("quote_id"):
        return "quote"
    if payload.get("workflow_id"):
        # A workflow's Send an email step, or its chat step replying in an email chat.
        return "workflow"
    return "manual"


def category_of(payload: dict[str, Any], source: Source) -> Category:
    """A workflow's email answers something that happened (an order, a form, a stage) and counts
    as transactional; a person's reply, a sequence step and a quote are sales emails."""
    if isinstance(payload.get("transactional"), bool):
        return "transactional" if payload["transactional"] else "sales"
    return "transactional" if source in ("workflow", "automation") else "sales"


def _int(value: object) -> int | None:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return None
    return number if 0 < number < 2**62 else None


def _step(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


PUBLIC_MAIL = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.co.in",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "icloud.com",
        "me.com",
        "rediffmail.com",
        "proton.me",
        "protonmail.com",
        "zoho.com",
        "zohomail.in",
        "aol.com",
    }
)


async def is_internal(
    db: AsyncSession, tenant_id: int, recipient: str, sender_address: str
) -> bool:
    """Someone in the company (a member's sign-in address, or the company's own mail domain)."""
    from janus_api.auth.models import User
    from janus_api.org.models import Membership

    if not recipient:
        return True
    domain = recipient.rsplit("@", 1)[-1]
    own = sender_address.strip().lower().rsplit("@", 1)[-1] if "@" in sender_address else ""
    if own and domain == own and domain not in PUBLIC_MAIL:
        return True
    member = await db.scalar(
        select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(Membership.tenant_id == tenant_id, func.lower(User.email) == recipient)
        .limit(1)
    )
    return member is not None


async def prepare(db: AsyncSession, message: Any, thread: Any, account: Any) -> int | None:
    """Adds tracking to an outbound email just before it is sent, when it should be tracked.
    Returns the tracking row's id, or None for an email that goes out plain. Never stops a send:
    anything unexpected leaves the email untracked."""
    payload: dict[str, Any] = dict(message.payload or {})
    if message.kind != "email" or message.direction != "outbound":
        return None
    if payload.get("html") or payload.get("tracking") is False:
        return None
    try:
        async with db.begin_nested():
            return await _prepare(db, message, thread, account, payload)
    except Exception as error:  # Tracking is a nicety; the customer's email matters more.
        log.warning('{"event": "email_tracking_skipped", "type": "%s"}', type(error).__name__)
        return None


async def _prepare(
    db: AsyncSession, message: Any, thread: Any, account: Any, payload: dict[str, Any]
) -> int | None:
    from janus_api.crm.models import Contact, Deal, Lead

    tenant_id = int(message.tenant_id)
    source = source_of(payload)
    category = category_of(payload, source)
    settings = await company_settings(db, tenant_id)
    if not settings[category]:
        return None
    contact = (
        await db.execute(
            select(Contact.id, Contact.email_tracking_opt_out).where(
                Contact.tenant_id == tenant_id, Contact.id == thread.contact_id
            )
        )
    ).first()
    if contact is None or contact.email_tracking_opt_out:
        return None
    recipient = str(payload.get("to") or "").strip().lower()
    sender_address = str((account.provider_config or {}).get("from_address") or "")
    if await is_internal(db, tenant_id, recipient, sender_address):
        return None
    lead_id = thread.lead_id
    owner_id = deal_id = None
    if lead_id is not None:
        owner_id = await db.scalar(
            select(Lead.owner_id).where(Lead.tenant_id == tenant_id, Lead.id == lead_id)
        )
        deal_id = await db.scalar(
            select(Deal.id).where(Deal.tenant_id == tenant_id, Deal.lead_id == lead_id)
        )
    text = str(payload.get("text") or "")
    links = find_links(text)
    sent = now()
    row = EmailTracking(
        tenant_id=tenant_id,
        message_id=message.id,
        conversation_id=thread.id,
        contact_id=contact.id,
        lead_id=lead_id,
        deal_id=deal_id,
        sender_id=message.sender_id,
        notify_user_id=owner_id or message.sender_id,
        source=source,
        category=category,
        sequence_id=_int(payload.get("sequence_id")),
        step_index=_step(payload.get("step_index")),
        workflow_id=_int(payload.get("workflow_id")),
        template_id=_int(payload.get("template_id")),
        quote_id=_int(payload.get("quote_id")),
        subject=str(payload.get("subject") or "")[:500],
        sent_at=sent,
        expires_at=sent + timedelta(days=int(settings["expiresDays"])),
        open_count=0,
        automatic_open_count=0,
        click_count=0,
        automatic_click_count=0,
    )
    db.add(row)
    await db.flush()
    for link in links:
        db.add(
            EmailTrackingLink(
                tenant_id=tenant_id,
                tracking_id=row.id,
                position=link.position,
                url=link.url,
                label=link.label[:200],
                click_count=0,
                automatic_click_count=0,
            )
        )
    await db.flush()
    tracked = {link.url: click_url(tenant_id, row.id, link.position) for link in links}
    message.payload = {
        **payload,
        "html": render_html(text, tracked, open_url(tenant_id, row.id)),
        "tracking_id": row.id,
    }
    return int(row.id)


# ── Recording opens and clicks (after the public endpoint has answered) ──────────────────────


class Limiter:
    """A small in-memory limit per key (an address or a token) and window, so the public
    endpoints cannot be used to inflate numbers or load the database. Hits over the limit still
    get their image or redirect; they are just not recorded."""

    def __init__(self, limit: int, seconds: float) -> None:
        self.limit, self.seconds = limit, seconds
        self.hits: dict[str, tuple[float, int]] = {}

    def allow(self, key: str) -> bool:
        stamp = time.monotonic()
        start, count = self.hits.get(key, (stamp, 0))
        if stamp - start >= self.seconds:
            start, count = stamp, 0
        if count >= self.limit:
            return False
        self.hits[key] = (start, count + 1)
        if len(self.hits) > 50_000:
            cutoff = stamp - self.seconds
            self.hits = {k: v for k, v in self.hits.items() if v[0] >= cutoff}
        return True


PER_ADDRESS = Limiter(120, 60)  # one network: 120 hits a minute
PER_TOKEN = Limiter(30, 3600)  # one email's pixel or one link: 30 recorded hits an hour


def factory() -> async_sessionmaker[AsyncSession]:
    return session_factory()


async def record_open(tenant_id: int, tracking_id: int, user_agent: str) -> None:
    try:
        async with factory()() as db, db.begin():
            await set_context(db, tenant_id=tenant_id)
            await _record(db, tenant_id, tracking_id, None, user_agent)
    except Exception as error:
        log.warning('{"event": "email_open_not_recorded", "type": "%s"}', type(error).__name__)


async def record_click(tenant_id: int, tracking_id: int, position: int, user_agent: str) -> None:
    try:
        async with factory()() as db, db.begin():
            await set_context(db, tenant_id=tenant_id)
            await _record(db, tenant_id, tracking_id, position, user_agent)
    except Exception as error:
        log.warning('{"event": "email_click_not_recorded", "type": "%s"}', type(error).__name__)


async def _record(
    db: AsyncSession, tenant_id: int, tracking_id: int, position: int | None, user_agent: str
) -> None:
    row = await db.scalar(
        select(EmailTracking)
        .where(EmailTracking.tenant_id == tenant_id, EmailTracking.id == tracking_id)
        .with_for_update()
    )
    stamp = now()
    if row is None or row.expires_at <= stamp:
        return
    after = (stamp - row.sent_at).total_seconds()
    if position is None:
        agent = classify(user_agent, after, "open")
        automatic = agent in AUTOMATIC
        row.open_count += 1
        row.automatic_open_count += int(automatic)
        row.first_opened_at = row.first_opened_at or stamp
        row.last_opened_at = stamp
        row.last_open_agent = agent
        if not automatic and row.first_human_open_at is None:
            row.first_human_open_at = stamp
        if not automatic and row.notified_at is None:
            row.notified_at = stamp
            await _notify(db, row, None)
        return
    link = await db.scalar(
        select(EmailTrackingLink)
        .where(
            EmailTrackingLink.tenant_id == tenant_id,
            EmailTrackingLink.tracking_id == row.id,
            EmailTrackingLink.position == position,
        )
        .with_for_update()
    )
    if link is None:
        return
    agent = classify(user_agent, after, "click")
    burst = await db.scalar(
        select(func.count())
        .select_from(EmailTrackingLink)
        .where(
            EmailTrackingLink.tenant_id == tenant_id,
            EmailTrackingLink.tracking_id == row.id,
            EmailTrackingLink.position != position,
            EmailTrackingLink.last_clicked_at >= stamp - timedelta(seconds=BURST_SECONDS),
        )
    )
    automatic = agent in AUTOMATIC or bool(burst)
    for target in (row, link):
        target.click_count += 1
        target.automatic_click_count += int(automatic)
        target.first_clicked_at = target.first_clicked_at or stamp
        target.last_clicked_at = stamp
    if not automatic and row.notified_at is None:
        row.notified_at = stamp
        await _notify(db, row, link)


async def _notify(db: AsyncSession, row: EmailTracking, link: EmailTrackingLink | None) -> None:
    """Tells the lead's owner (or whoever sent it) once, on the first likely-human open or
    click. The bell, browser and email follow their notification preferences."""
    from janus_api.crm import notifications
    from janus_api.crm.models import Contact

    name = await db.scalar(
        select(Contact.name).where(Contact.tenant_id == row.tenant_id, Contact.id == row.contact_id)
    )
    who = (name or "").strip() or "The customer"
    subject = f"“{row.subject[:80]}”" if row.subject else "your email"
    title = (
        f"{who} clicked {link.label or 'a link'} in {subject}"
        if link is not None
        else f"{who} opened {subject}"
    )
    if row.deal_id:
        target = f"/deals/{row.deal_id}?{notifications.WS}"
    elif row.lead_id:
        target = f"/leads/{row.lead_id}?{notifications.WS}"
    else:
        target = f"/customers/{row.contact_id}?{notifications.WS}"
    await notifications.tell(
        db,
        row.tenant_id,
        row.notify_user_id,
        "email_engaged",
        title,
        target,
        body="First open or click from a mail app or browser.",
        record_id=row.lead_id or row.contact_id,
    )


# ── What the team sees ──────────────────────────────────────────────────────────────────────


def summary(row: EmailTracking) -> str:
    """The opens in words ("Opened 3 times"); the screen adds the time and the clicks."""
    if row.open_count == 0 and row.click_count == 0:
        return "Not opened yet"
    parts: list[str] = []
    if row.open_count:
        times = "once" if row.open_count == 1 else f"{row.open_count} times"
        maybe = row.first_human_open_at is None and row.click_count == row.automatic_click_count
        parts.append(f"Opened {times}" + (" (may be automatic)" if maybe else ""))
    elif row.click_count:
        parts.append("Not seen opening (images may be off)")
    return " · ".join(parts)


def record_filter(kind: str, record_id: int, lead_id: int | None, deal_id: int | None) -> Any:
    if kind == "lead":
        conds = [EmailTracking.lead_id == record_id]
        if deal_id is not None:
            conds.append(EmailTracking.deal_id == deal_id)
        return or_(*conds)
    if kind == "deal":
        conds = [EmailTracking.deal_id == record_id]
        if lead_id is not None:
            conds.append(EmailTracking.lead_id == lead_id)
        return or_(*conds)
    return EmailTracking.contact_id == record_id


async def for_record(
    db: AsyncSession, tenant_id: int, condition: Any, limit: int = 50
) -> list[tuple[EmailTracking, list[EmailTrackingLink]]]:
    rows = (
        await db.scalars(
            select(EmailTracking)
            .where(EmailTracking.tenant_id == tenant_id, condition)
            .order_by(EmailTracking.sent_at.desc(), EmailTracking.id.desc())
            .limit(limit)
        )
    ).all()
    if not rows:
        return []
    links = (
        await db.scalars(
            select(EmailTrackingLink)
            .where(
                EmailTrackingLink.tenant_id == tenant_id,
                EmailTrackingLink.tracking_id.in_([r.id for r in rows]),
            )
            .order_by(EmailTrackingLink.tracking_id, EmailTrackingLink.position)
        )
    ).all()
    by_row: dict[int, list[EmailTrackingLink]] = {}
    for link in links:
        by_row.setdefault(link.tracking_id, []).append(link)
    return [(row, by_row.get(row.id, [])) for row in rows]


@dataclass
class Counts:
    tracked: int = 0
    opened: int = 0
    opened_likely_human: int = 0
    clicked: int = 0
    clicked_likely_human: int = 0


def _count_columns() -> list[Any]:
    return [
        func.count(EmailTracking.id),
        func.count().filter(EmailTracking.open_count > 0),
        func.count().filter(
            or_(
                EmailTracking.first_human_open_at.is_not(None),
                EmailTracking.click_count > EmailTracking.automatic_click_count,
            )
        ),
        func.count().filter(EmailTracking.click_count > 0),
        func.count().filter(EmailTracking.click_count > EmailTracking.automatic_click_count),
    ]


def _counts(row: Any) -> Counts:
    return Counts(*(int(value or 0) for value in row))


async def template_counts(db: AsyncSession, tenant_id: int, template_id: int) -> Counts:
    row = (
        await db.execute(
            select(*_count_columns()).where(
                EmailTracking.tenant_id == tenant_id, EmailTracking.template_id == template_id
            )
        )
    ).one()
    return _counts(row)


async def sequence_step_counts(db: AsyncSession, conditions: list[Any]) -> dict[int, Counts]:
    """Tracked, opened and clicked per step, for the enrolments the report already scoped."""
    from janus_api.crm.sequences_models import SequenceEnrollment, SequenceStepExecution

    rows = (
        await db.execute(
            select(SequenceStepExecution.step_index, *_count_columns())
            .join(SequenceEnrollment, SequenceEnrollment.id == SequenceStepExecution.enrollment_id)
            .join(
                EmailTracking,
                and_(
                    EmailTracking.tenant_id == SequenceStepExecution.tenant_id,
                    EmailTracking.message_id == SequenceStepExecution.message_id,
                ),
            )
            .where(*conditions, SequenceStepExecution.status == "sent")
            .group_by(SequenceStepExecution.step_index)
        )
    ).all()
    return {int(row[0]): _counts(row[1:]) for row in rows}
